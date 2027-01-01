#!/usr/bin/env python3
"""LanSync v1.12.3 - 轻量文件同步（局域网 / 互联网设备 / 本地文件夹，仅依赖 Python 标准库）

比较规则：内容哈希（blake2b）+ 文件大小 + 修改时间。哈希有缓存（同步文件夹里的
  .lansync_meta.json，同时保存该文件夹的固定 ID），文件没变就不重算，只有第一次扫描慢。
冲突检测：lansync_state.json（程序旁边）记住每对设备上次同步成功时的共同版本做基准。
  双向模式下两边都改过同一文件且内容不同 -> 冲突，跳过并列清单，不会互相覆盖；
  只有一边改过 -> 用改过的那边，哪怕它的修改时间更旧（两台电脑时钟不准也不怕）。
  解决冲突：保留想留的一边，把另一边删掉或改名再同步；或用单向模式以一边为准。
  第一次同步（还没有基准）仍按旧规则：新的覆盖旧的，时间相同内容不同 -> 冲突跳过。
同步方向（谁是主）：
  ↔ 双向      ：缺的补齐、改过的传播、两边都改的报冲突（不同步删除）
  本机 → 对方 ：本机是主，对方变得和本机一致，可选删除对方多余文件
  对方 → 本机 ：对方是主，本机变得和对方一致，可选删除本机多余文件
配置记忆：lansync_settings.json 保存当前配置和最近 10 套使用过的配置（界面“对方”下拉里可一键恢复）。
  口令在 Windows 上用 DPAPI 加密后存盘（绑定当前用户，换电脑/换账号解不开，需重新输入）。
空目录也会同步；指向同步文件夹外面的符号链接/联接不会被跟随读写。
本地文件夹同步走快速复制：大文件读写流水线+4MB 缓冲（借 FastCopy 思路），无哈希时用系统原生复制。
传输：HTTP/1.1 长连接 + 多连接并发 + 1MB 块 + sendfile，口令用 HMAC 签名（不明文传输）。
大文件（≥10MB）上传/下载自动多连接分段并行（段数=并发×8，上限 32），断点续传按段记录。
断点续传：传一半断了（或手动停止）临时文件保留，下次同步只传剩下的部分；
  续传前核对大小+哈希，版本对不上就重传；传完校验整个文件哈希，拼错自动删掉重传。
  超过 7 天没续上的残片会在扫描时自动清理。
忽略规则：debug/（任意层级的 debug 目录）、*.tmp（按名称匹配）；也可写在同步文件夹的 .lansyncignore 里，每行一条。
仅同步：填了就只同步匹配的文件（如 *.sh），其余文件两边都不动；留空同步全部。
默认不同步（根目录下）：logs/、sync_folder/、.git/、.gitignore、程序本身
  （LanSync.exe/lansync.py/lsync.sh 及带版本号的 lansync_v*.py、lsync_v*.sh）、
  lansync_settings.json、lansync_state.json、.lansync_meta.json、.lansync_backup/、续传残片，
  以及 Linux 家目录的 .ssh/、.config/、.bash_history、.bashrc、.lesshst、.profile
  （同步 /root 时这些本机文件不会被同步、覆盖或删除）。
设计取向：简易同步、注重效率，传输不加密（口令只做身份签名，默认 666666、
  不允许空口令，两边需一致，建议改成自己的口令）。请在局域网、
  私有网络或白名单环境中使用，不要把端口直接暴露到公网；跨网络请走自己的私有网络。
被覆盖/被删除的文件都会先放进 .lansync_backup/时间戳/ ，可以找回。
与 v1.4/v1.5 兼容：新旧版本可以互相同步，只是旧版那侧没有哈希/冲突/续传保护（自动退回全量传输）。

用法：
  python lansync.py                                   # 图形界面
  python lansync.py serve 文件夹 [--key 口令] [--port 8765] [--mode two|push|pull] [--only "*.sh"]
  python lansync.py sync 文件夹 对方 [--mode two|push|pull] [--delete] [--dry] [--no-hash]
                         [--key 口令] [--only "*.sh"] [--every 秒] [--ignore "debug/,*.tmp"] [--workers 4]
    其中"对方"可以是 IP[:端口]，也可以是另一个本地文件夹路径
与 lsync 菜单脚本（lsync_v1.x.sh）配合：菜单脚本调用上面的 serve/sync/speed 命令，
  口令只允许英文、数字和 - _ .（乱码口令会被拒绝并报错），端口 8765 同步 / 8766 发现，
  失败时退出码非 0，方便脚本判断；后台运行时日志立即刷新、不乱码。
"""
import argparse, collections, fnmatch, hashlib, hmac, http.client, io, json, os, queue, re, shutil, socket, tempfile
import logging, logging.handlers, subprocess, sys, threading, time, urllib.parse, uuid
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "1.12.6"
# ---------- 界面语言 zh / en ----------
LANG = os.environ.get("LANSYNC_LANG", "zh")
TR = {
 "文件同步": "File Sync", "本机文件夹": "Local folder", "选择…": "Browse…", "共享口令": "Shared key",
 "应用": "Apply", "（两边需一致；传输不加密，请走私有网络/白名单）": "(must match on both sides; transfer is NOT encrypted, use a private network / allowlist)",
 "对方": "Peer", "搜索设备": "Find devices", "选本地文件夹…": "Local folder…",
 "下拉里有历史记录（选中恢复当时整套配置）和局域网设备；也可直接填互联网 IP:端口，或选本地文件夹":
 "Dropdown: history (restores the whole config) and LAN devices; or type an internet IP:port, or pick a local folder",
 "同步方向（谁是主）": "Sync direction (who is master)",
 "↔  双向同步：互相传播，冲突报出": "↔  Two-way: changes propagate both ways, conflicts reported",
 "→  本机 → 对方：本机是主": "→  Local → Peer: local is master",
 "←  对方 → 本机：对方是主": "←  Peer → Local: peer is master",
 "预览（不执行）": "Preview (dry run)", "立即同步": "Sync now", "停止": "Stop",
 "自动同步，每": "Auto sync every", "秒": "s", "  并发": "  workers",
 "单向时删除从机多余文件（先备份）": "One-way: delete extra files on slave (backed up first)",
 "忽略规则": "Ignore rules", "逗号分隔，目录加 /": "comma separated, dirs end with /",
 "仅同步": "Only sync", "空=全部，如 *.sh": "empty = all, e.g. *.sh",
 "传输进度": "Progress", "空闲，等待同步": "Idle, waiting to sync",
 "日志 / 预览列表": "Log / Preview list", "清空显示": "Clear", "打开日志文件夹": "Open log folder",
 "完整日志自动保存到文件": "Full log is saved to file automatically",
 "日志": "Log", "预览列表": "Preview list", "同步选中": "Sync selected", "全选": "Select all",
 "双击单个同步，Ctrl/Shift 多选，右键菜单": "Double-click syncs one, Ctrl/Shift multi-select, right-click menu",
 "动作": "Act", "文件": "File", "大小": "Size", "同步全部": "Sync all", "重新预览": "Preview again",
 "双向": "Two-way", "本机为主": "Local master", "对方为主": "Peer master", "局域网发现": "LAN",
 "上次": "last time", "确认": "Confirm",
 "将删除从机上多余的文件（会先放进 .lansync_backup 备份）。\n确定继续吗？":
 "Extra files on the slave will be deleted (moved to .lansync_backup first).\nContinue?",
 "自动同步会反复执行「删除从机多余文件」。\n确定吗？":
 "Auto sync will repeatedly delete extra files on the slave.\nAre you sure?",
 "自动同步会反复执行「删除从机多余文件」。\n确定开启吗？":
 "Auto sync will repeatedly delete extra files on the slave.\nEnable it?",
 "两边地位相同：": "Both sides are equal:", "本机": "Local", "谁的文件新就用谁的，缺的互相补齐，不会删除任何文件。":
 "Newer file wins, missing files are filled in, nothing is deleted.",
 "主（以它为准）：": "Master (source of truth): ", "从（将被改动）：": "Slave (will be changed): ",
 "从机上的差异文件会被主机版本覆盖；": "Differing files on the slave will be overwritten by the master;",
 "从机多余的文件会被删除（旧版本先放进备份）。": "Extra files on the slave will be deleted (old versions backed up first).",
 "从机多余的文件保留不动。": "Extra files on the slave are kept.",
 "（尚未选择）": "(not selected)",
 # 日志短语
 "提示：传输不加密，请在局域网/私有网络/白名单环境中使用，勿直接暴露公网":
 "Note: transfer is NOT encrypted. Use on LAN / private network / allowlist only, never expose to the public internet",
 "日志目录：": "log folder: ", "本机服务已就绪：": "Local service ready: ", "，目录 ": ", folder ",
 "正在搜索局域网设备…": "Searching LAN devices…", "（对方需先打开本工具）": "(peer must open LanSync first)",
 "找到 ": "Found ", " 台设备": " device(s)", "已恢复历史配置：": "Restored history config: ",
 "服务启动失败（端口被占用？）：": "Service failed to start (port in use?): ",
 "口令不能为空，已恢复默认口令": "Key cannot be empty, restored default key",
 "⚠ 正在使用默认口令，建议改成自己的": "⚠ Using the default key — change it to your own",
 "无法打开日志文件夹：": "Cannot open log folder: ",
 "✗ 无法同步：": "✗ Cannot sync: ", "两个文件夹不能相同，也不能互相包含":
 "The two folders must not be the same or contain each other",
 "请先选择对方设备或文件夹": "Select a peer device or folder first",
 "口令不一致，或两台电脑系统时间相差超过 5 分钟":
 "Key mismatch, or the two computers' clocks differ by more than 5 minutes",
 "正在停止…": "Stopping…", "已停止": "Stopped",
 "预览列表共 ": "Preview list: ", " 项：双击单个同步，或多选后点「同步选中」":
 " item(s): double-click to sync one, or multi-select then Sync selected",
 "预览列表里先选文件（冲突项不能直接同步，需手动处理）":
 "Select files in the preview list first (conflicts need manual handling)",
 "同步选中 ": "Sync selected ", " 项": " item(s)", "单独同步：": "Sync single: ",
 "是冲突：保留想要的一边，删掉/改名另一边再同步":
 "is a conflict: keep the side you want, delete/rename the other, then sync again",
 "—— 开始：": "—— Start: ", "预览": "preview", "同步": "sync", "，模式=": ", mode=",
 "，删除多余=": ", delete_extra=", "，并发=": ", workers=", "，计划 ": ", planned ",
 "忽略规则=": "ignore=", "，仅同步=": ", only=",
 "预览：共 ": "Preview: ", " 项，需传输 ": " item(s), to transfer ",
 "预 ": "preview ",
 "预览：文件已一致": "Preview: already in sync", "（⚠冲突 ": " (⚠ conflicts: ", " 项）": ")",
 "，另有 ": ", plus ", " 个目录动作": " folder action(s)",
 "已经是一致的，无需同步": "Already in sync, nothing to do",
 "完成：成功 ": "Done: ", "已停止：成功 ": "Stopped: ", "，失败 ": " ok, failed ",
 "，冲突跳过 ": ", conflicts skipped ", "，共传输 ": ", transferred ",
 "，平均 ": ", avg ", "，用时 ": ", time ",
 "冲突清单（共 ": "Conflicts (", " 项，已跳过）：": " skipped):",
 "解决冲突：保留想留的一边，把另一边删掉或改名后再同步；或用单向模式以一边为准。":
 "Resolve: keep one side, delete or rename the other, then sync; or use one-way mode.",
 "失败清单（共 ": "Failures (", "，仅列前 20 项，完整见日志文件": ", first 20 only, full list in log file",
 "✗ 失败 ": "✗ Failed ", "新建目录 ": "Created ", "删除空目录 ": "Removed empty ",
 " 个": " folder(s)", "⚠ 冲突(两边都改过或判不出新旧，已跳过)":
 "⚠ conflict (both sides changed, skipped)",
 "↑ 上传": "↑ upload", "↓ 下载": "↓ download", "✖ 删除本机": "✖ delete local", "✖ 删除对方": "✖ delete peer",
 "当前：": "Now: ", "   （另有 ": "   (+", " 个并行传输）": " parallel)",
 "文件 ": "Files ", "  ·  剩余 ": "  ·  ETA ",
 "…（此处省略 ": "…(", " 行，完整内容见日志文件）": " lines omitted, full log in file)",
 "自动重试 ": "retry ", "（续传）": " (resume)", "哈希校验失败，文件已损坏或传输中被改动，将重新传输":
 "Hash check failed, file corrupted or modified in transit, will retransfer",
 "哈希校验失败，文件已损坏或复制中被改动，将重新传输":
 "Hash check failed, file corrupted or modified while copying, will retransfer",
 "连接中断": "connection dropped", "（已收到 ": " (received ",
 "对方不支持分段下载": "peer does not support segmented download",
 "对方不支持分段上传": "peer does not support segmented upload",
 "对方不支持区间请求": "peer does not support range requests",
 "分段上传被对方拒绝：": "Segmented upload rejected by peer: ",
 "续传位置对不上": "resume position mismatch", "非法路径": "illegal path",
 "非法参数": "illegal parameter", "非法传输参数": "illegal transfer parameter",
 "源文件在复制中变小了": "source file shrank while copying", "源文件读取失败": "cannot read source file",
 "出错：": "Error: ",
 "轻量文件同步": "Lightweight file sync", "仅作为被同步端运行": "Run as sync peer only",
 "口令，默认": "key, default", "two 双向 / push 本机是主（对方只能拉）/ pull 对方是主（对方只能写）":
 "two = two-way / push = local master (peer can only pull) / pull = peer master (peer can only write)",
 "two 双向 / push 本机是主 / pull 对方是主": "two = two-way / push = local master / pull = peer master",
 "仅同步匹配的文件，逗号分隔，如": "only sync matching files, comma separated, e.g.",
 "同步到对方（IP 或本地文件夹）": "Sync with peer (IP or local folder)",
 "IP[:端口] 或 本地文件夹路径": "IP[:port] or local folder path", "IP[:端口]": "IP[:port]",
 "单向模式下删除从机多余文件": "one-way: delete extra files on slave",
 "关闭哈希校验与冲突检测，只比大小+修改时间（大文件库首次扫描更快）":
 "disable hash check and conflict detection, compare size+mtime only",
 "只预览，不执行": "preview only, do not execute",
 "忽略规则，逗号分隔，如": "ignore rules, comma separated, e.g.",
 "并发连接数 1-8": "worker connections 1-8", "每 N 秒重复": "repeat every N seconds",
 "测速：多连接拉对方内存数据，测纯网络吞吐": "speed test: multi-connection memory transfer",
 "连接数，默认 16": "connections, default 16", "总数据量 MB，默认 512": "total MB, default 512",
 "测上传（默认测下载）": "test upload (default download)",
 "✗ 口令不合法：只支持英文、数字和 - _ . 三个符号，": "✗ Invalid key: only letters, digits and - _ . allowed,",
 "出现乱码/中文/空格请修正后重新输入。": "fix any garbled/Chinese/space characters and retry.",
 "✗ 服务启动失败：端口 ": "✗ Service failed to start: port ", " 打不开（": " cannot open (",
 "常见原因：已经有一个 LanSync 服务在运行，或端口被占用/无权限。":
 "Common cause: another LanSync service is running, or the port is taken / no permission.",
 "服务运行中（": "Service running (", "），端口 ": "), port ",
 "本机是主，对方只能拉": "local master, peer can only pull",
 "对方是主，对方只能写": "peer master, peer can only write",
 "提示：双向模式不同步删除，--delete 不生效（单向 push/pull 才生效）":
 "Note: two-way mode does not sync deletions, --delete has no effect (one-way only)",
 "（Ctrl+C 退出）": "(Ctrl+C to quit)", "共 ": "Total ", " 秒，平均 ": " s, avg ",
 "测速": "Speed test", "（上传）": " (upload)", " 连接，每连接 ": " conns, each ",
 " MB（内存数据，不读盘不写盘）": " MB (memory data, no disk)",
 "（续传，跳过已传的 ": " (resume, skipping ", "发送 ": "Send ",
 " 中断（还剩 ": " interrupted (", " 字节）：": " bytes left): ",
 "：本地文件夹用完整路径，设备用最后的 IP:端口": ": full path for local folders, last IP:port for devices",
}

_TR_SORTED = sorted(TR.items(), key=lambda kv: -len(kv[0]))
_TR_REV = {v: k for k, v in TR.items()}

def tr(s):
    """LANG=en 时把中文界面/日志短语换成英文；zh 原样返回"""
    if LANG != "en" or not isinstance(s, str):
        return s
    if s in TR:
        return TR[s]
    for zh, en in _TR_SORTED:
        if zh in s:
            s = s.replace(zh, en)
    return s

HTTP_PORT, DISC_PORT = 8765, 8766
DEFAULT_KEY = "666666"  # 默认口令（不允许空口令）；两边需一致，建议改成自己的
KEY_RE = re.compile(r"^[A-Za-z0-9._-]+$")  # 与 lsync 菜单脚本一致：乱码/中文/空格口令不接受


def valid_key(key):
    return bool(KEY_RE.match(key or ""))


# 终端编码不是 UTF-8 时（Linux 的 C/POSIX locale、Windows 控制台）中文日志容易乱码甚至报错，
# 统一把标准输出/错误切到 UTF-8，无法编码的字符替换显示，不让程序崩。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
BACKUP, TMP, TOL = ".lansync_backup", ".lansync_tmp", 2  # TOL: 时间容差(秒)
TMPMETA = ".lansync_tmp.json"  # 续传记录：临时文件是哪个版本、已传多少（与 .lansync_tmp 成对出现）
META = ".lansync_meta.json"  # 同步文件夹内：文件夹固定 ID + 哈希缓存（不同步它本身）
# 默认不同步（仅同步文件夹根目录下，大小写不敏感）：程序运行时产生的文件/目录、
# 程序本身，以及 Linux 家目录的本机文件（同步 /root 时不碰它们）。
# 子文件夹里的同名项不受影响（如 sub/logs 照常同步）。
ROOT_EXCLUDE_FILES = {META, "lansync_settings.json", "lansync_state.json", ".gitignore",
                      ".bash_history", ".bashrc", ".lesshst", ".profile",
                      ".lsync.conf", ".lsync.log", ".lsync-server.log",
                      ".lsync-server.pid", ".lsync-sync.pid", ".lsync-sync.daemon",
                      "lansync.exe", "lansync.py", "lsync.sh",
                      os.path.basename(sys.argv[0]).lower(),
                      os.path.basename(__file__).lower()}
# 带版本号的程序副本也默认不同步（如 lansync_v1.10.8.py、lsync_v1.6.sh）
ROOT_EXCLUDE_PATTERNS = ("lansync_v*.py", "lsync_v*.sh")
ROOT_EXCLUDE_DIRS = {"logs", "sync_folder", ".git", "__pycache__",
                     ".ssh", ".config", ".lsync", BACKUP}


def default_excluded(rel):
    parts = rel.split("/")
    first = parts[0].lower()
    if first in ROOT_EXCLUDE_DIRS:
        return True
    if len(parts) != 1:
        return False
    return first in ROOT_EXCLUDE_FILES or any(
        fnmatch.fnmatch(first, p) for p in ROOT_EXCLUDE_PATTERNS)
def _sign(key, method, path, body_tag=""):
    """签名覆盖 时间戳|一次性随机数|方法|路径|内容标记，防抓包重放和换内容。
    body_tag: 小 body 用 sha256，流式上传用文件哈希或 len:<字节数>。"""
    ts, nonce = str(int(time.time())), uuid.uuid4().hex
    sig = hmac.new(key.encode(), f"{ts}|{nonce}|{method}|{path}|{body_tag}".encode(),
                   "sha256").hexdigest()
    return {"X-Ts": ts, "X-Nonce": nonce, "X-Body": body_tag, "X-Sig": sig}


def _body_tag(body, extra):
    if extra and "X-Body" in extra:
        return extra["X-Body"]
    if body is None:
        return hashlib.sha256(b"").hexdigest()
    if isinstance(body, (bytes, bytearray)):
        return hashlib.sha256(bytes(body)).hexdigest()
    if isinstance(body, io.BytesIO):
        return hashlib.sha256(body.getvalue()).hexdigest()
    return "stream"


BLOCK = 1 << 20  # 传输块大小 1MB
MY_ID = uuid.uuid4().hex
_meta_lock = threading.Lock()
ICON_PNG_B64 = (
    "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"
    "Lbc09fn8/wOGRsXVschLpwAAAABJRU5ErkJggg=="
)  # 内嵌图标（青色双箭头），窗口/任务栏不再是 Tk 蓝羽毛


# ---------- 文件工具 ----------
def _load_meta(root):
    try:
        with open(os.path.join(root, META), encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            d.setdefault("cache", {})
            return d
    except (OSError, ValueError):
        pass
    return {"cache": {}}


def _save_meta(root, meta):
    """原子写入；文件夹不可写时静默放弃（下次扫描重算哈希，ID 退回按路径识别）"""
    tmp = os.path.join(root, META + TMP)
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False)
        os.replace(tmp, os.path.join(root, META))
        return True
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False


def folder_id(root):
    """同步文件夹的固定 ID（存在 .lansync_meta.json）：IP 变了、文件夹改名了，基准状态都还能对上。
    写不进去时返回 None，调用方退回用 IP/路径识别。"""
    with _meta_lock:
        meta = _load_meta(root)
        if meta.get("id"):
            return meta["id"]
        meta["id"] = uuid.uuid4().hex
        return meta["id"] if _save_meta(root, meta) else None


def _file_hash(p, st, cache, rel):
    """内容哈希（blake2b-128）。缓存命中条件：大小 + 修改时间(纳秒) + 文件标识(ino) 全相同；
    ino 能识别"内容换了但大小和修改时间被还原"的文件替换。刚修改过的文件不信任缓存（防时间粒度粗）。"""
    ent = cache.get(rel)
    if (isinstance(ent, list) and len(ent) == 5 and ent[0] == st.st_size and ent[1] == st.st_mtime_ns
            and ent[2] == st.st_ino and (st.st_ino or st.st_mtime_ns + 2_000_000_000 < ent[4])):
        return ent[3]
    h = hashlib.blake2b(digest_size=16)
    try:
        with open(p, "rb") as f:
            while True:
                b = f.read(BLOCK)
                if not b:
                    break
                h.update(b)
        st2 = os.stat(p)
    except OSError:
        return None
    if (st2.st_size, st2.st_mtime_ns) != (st.st_size, st.st_mtime_ns):
        return None  # 读的过程中文件被改了：这次哈希不可信，退回时间+大小比较
    digest = h.hexdigest()
    cache[rel] = [st.st_size, st.st_mtime_ns, st.st_ino, digest, time.time_ns()]
    return digest


def scan(root, use_hash=True):
    """返回 {相对路径: [大小, 修改时间(秒), 内容哈希或 None]}（v1.4 的清单只有前两项，读取时兼容）"""
    out = {}
    with _meta_lock:
        meta = _load_meta(root)
        cache = meta["cache"] if use_hash else {}
        dirty = False
        if not meta.get("id"):
            meta["id"] = uuid.uuid4().hex
            dirty = True
        for d, dirs, files in os.walk(root):
            dirs[:] = [x for x in dirs if x != BACKUP
                       and not (d == root and x.lower() in ROOT_EXCLUDE_DIRS)]
            for f in files:
                if f.endswith((TMP, TMPMETA)):
                    # 续传残片不参与同步；超过 7 天没续上的自动清理，免得占地方
                    try:
                        p0 = os.path.join(d, f)
                        if time.time() - os.path.getmtime(p0) > 7 * 86400:
                            os.remove(p0)
                    except OSError:
                        pass
                    continue
                if d == root and default_excluded(f):
                    continue
                p = os.path.join(d, f)
                if os.path.islink(p) and not os.path.realpath(p).startswith(
                        os.path.realpath(root) + os.sep):
                    continue  # 指向文件夹外面的链接不参与同步
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                rel = os.path.relpath(p, root).replace(os.sep, "/")
                digest = None
                if use_hash:
                    before = cache.get(rel)
                    digest = _file_hash(p, st, cache, rel)
                    dirty = dirty or cache.get(rel) is not before
                out[rel] = [st.st_size, int(st.st_mtime), digest]
        if use_hash:  # 清掉已不存在文件的缓存条目，避免缓存无限长大
            stale = [k for k in cache if k not in out]
            for k in stale:
                del cache[k]
            dirty = dirty or bool(stale)
        if dirty:
            _save_meta(root, meta)
    return out


def scan_dirs(root):
    """所有子目录相对路径（空目录也要同步；备份目录和符号链接目录除外）"""
    out = []
    for d, dirs, _ in os.walk(root):
        dirs[:] = [x for x in dirs if x != BACKUP and not os.path.islink(os.path.join(d, x))
                   and not (d == root and x.lower() in ROOT_EXCLUDE_DIRS)]
        for x in dirs:
            out.append(os.path.relpath(os.path.join(d, x), root).replace(os.sep, "/"))
    return out


def safe(root, rel):
    """把相对路径解析到同步文件夹内；符号链接/联接指向外面的一律拒绝（防逃逸读写）。
    不规范的段（空/./..，Windows 下还有反斜杠/冒号/尾随点空格）直接拒绝，
    防 ./.ssh、x/../.ssh 这类写法绕过默认排除检查；解析后的真实路径再查一次排除
    （挡 8.3 短文件名、联接等），备份目录是程序内部用的，放行。"""
    for x in rel.split("/"):
        if x in ("", ".", "..") or (os.name == "nt" and ("\\" in x or ":" in x or x[-1] in ". ")):
            raise ValueError("非法路径")
    base = os.path.realpath(root)
    p = os.path.realpath(os.path.join(base, *rel.split("/")))
    prefix = base if base.endswith(os.sep) else base + os.sep
    if p != base and not p.startswith(prefix):
        raise ValueError("非法路径")
    if p != base:
        real_rel = os.path.relpath(p, base).replace(os.sep, "/")
        if real_rel.split("/")[0].lower() != BACKUP and default_excluded(real_rel):
            raise ValueError("非法路径")
    return p


def parse_ignore(text):
    """忽略规则：逗号或换行分隔。debug/ 表示任意层级名为 debug 的目录；*.tmp 按名称匹配；# 开头为注释"""
    return [x.strip() for x in re.split(r"[,\n]", text or "") if x.strip() and not x.strip().startswith("#")]


def load_ignore_file(folder):
    try:
        with open(os.path.join(folder, ".lansyncignore"), encoding="utf-8") as f:
            return parse_ignore(f.read())
    except OSError:
        return []


def ignored(rel, pats):
    """debug/ 任意层级目录；*.tmp 按名称；foo/bar 或 foo/bar/ 匹配该路径及其下所有文件"""
    parts = rel.split("/")
    for p in pats:
        if p.endswith("/") and "/" not in p[:-1]:
            if any(fnmatch.fnmatch(x, p[:-1]) for x in parts[:-1]):
                return True
        elif "/" in p:
            base = p.rstrip("/")
            if rel == base or rel.startswith(base + "/") or fnmatch.fnmatch(rel, base) \
                    or fnmatch.fnmatch(rel, base + "/*"):
                return True
        elif any(fnmatch.fnmatch(x, p) for x in parts):
            return True
    return False


def trash(root, rel):
    """把文件移进备份目录（用于覆盖和删除）"""
    p = safe(root, rel)
    if os.path.isfile(p):
        bp = safe(root, f"{BACKUP}/{time.strftime('%Y%m%d-%H%M%S')}/{rel}")
        os.makedirs(os.path.dirname(bp), exist_ok=True)
        n = 1
        while os.path.exists(bp):  # 同一秒内多次覆盖同一文件：备份不互相顶掉
            bp = safe(root, f"{BACKUP}/{time.strftime('%Y%m%d-%H%M%S')}/{rel}.{n}")
            n += 1
        shutil.move(p, bp)


class ResumeMismatch(IOError):
    """续传位置对不上（残片被动过/版本变了）：调用方应从头重传"""


def _partial_match(meta, total, digest, mtime):
    """残片记录与这次要传的版本是否同一份：大小必须相同；有哈希比哈希，没哈希比修改时间"""
    if not isinstance(meta, dict) or meta.get("total") != total:
        return False
    if digest and meta.get("hash"):
        return meta["hash"] == digest
    return meta.get("mtime") == mtime


def _clean_partial(tmp):
    for x in (tmp, tmp + ".json"):
        try:
            os.remove(x)
        except OSError:
            pass


def partial_info(root, rel, total, digest, mtime):
    """目标处已有的续传残片有多少字节可用；版本对不上或记录缺失则清掉残片，返回 0"""
    tmp = safe(root, rel) + TMP
    try:
        with open(tmp + ".json", encoding="utf-8") as f:
            meta = json.load(f)
        have = os.path.getsize(tmp)
    except (OSError, ValueError):
        _clean_partial(tmp)
        return 0
    if not _partial_match(meta, total, digest, mtime) or have > total:
        _clean_partial(tmp)
        return 0
    if meta.get("ranges"):  # 分段下载残片：临时文件已预分配，实际进度看各段记录
        return sum(r[2] for r in meta["ranges"])
    return have


def _prepare_tmp(root, rel, offset, total, digest, mtime):
    """准备目标临时文件：续传时核对残片，新传时先写续传记录。返回 (目标路径, 临时路径)"""
    p = safe(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + TMP
    if offset:
        if partial_info(root, rel, total, digest, mtime) != offset:
            raise ResumeMismatch("续传位置对不上")
    else:
        # 先写续传记录再写数据：中途断电/崩溃，残片也能被认出来
        with open(tmp + ".json", "w", encoding="utf-8") as f:
            json.dump({"total": total, "hash": digest, "mtime": mtime}, f)
    return p, tmp


def _finalize_tmp(root, rel, p, tmp, mtime):
    trash(root, rel)
    os.replace(tmp, p)
    os.utime(p, (mtime, mtime))
    try:
        os.remove(tmp + ".json")
    except OSError:
        pass


def _hash_partial(tmp, h):
    with open(tmp, "rb") as f:
        while True:
            b = f.read(BLOCK)
            if not b:
                break
            h.update(b)


def store(root, rel, src, n, mtime, offset=0, total=None, digest=None, body_hash=None):
    """把 src 的 n 字节写到目标文件。offset>0 表示续传：接在已有残片后面写。
    中断时保留残片+记录供下次续传；传完校验哈希（有哈希时），不对就删残片报错重传。"""
    if n < 0 or offset < 0 or (total is not None and not 0 <= offset + n <= total):
        raise ValueError("非法传输参数")
    total = n if total is None else total
    p, tmp = _prepare_tmp(root, rel, offset, total, digest, mtime)
    h = hashlib.blake2b(digest_size=16) if digest else None
    bh = hashlib.sha256() if body_hash else None  # 本次请求体的哈希，防链路换内容（关文件哈希时也查）
    if h and offset:  # 校验要覆盖整个文件，先把已有残片读进哈希（本地读盘，比重传便宜）
        _hash_partial(tmp, h)
    with open(tmp, "ab" if offset else "wb") as f:
        left = n
        while left > 0:
            b = src.read(min(BLOCK, left))
            if not b:
                # 残片保留续传；报出已收到多少，方便判断是链路反复断还是卡在同一位置
                raise IOError(f"连接中断（已收到 {hsize(offset + n - left)} / {hsize(total)}）")
            f.write(b)
            if h:
                h.update(b)
            if bh:
                bh.update(b)
            left -= len(b)
    if bh and bh.hexdigest() != body_hash:
        _clean_partial(tmp)
        raise IOError("内容校验失败，传输中被改动，将重新传输")
    if offset + n < total:
        return  # 还没传完（理论上不该发生）：残片留着续传
    if h and h.hexdigest() != digest:
        _clean_partial(tmp)
        raise IOError("哈希校验失败，文件已损坏或传输中被改动，将重新传输")
    _finalize_tmp(root, rel, p, tmp, mtime)


_range_locks = {}
_range_locks_guard = threading.Lock()


def _range_lock(root, rel):
    with _range_locks_guard:
        return _range_locks.setdefault(os.path.join(root, rel), threading.Lock())


def _save_ranges(tmp, total, digest, mtime, ranges):
    with open(tmp + ".json", "w", encoding="utf-8") as f:
        json.dump({"total": total, "hash": digest, "mtime": mtime, "ranges": ranges}, f)


def put_init(root, rel, total, mtime, digest, ranges):
    """分段上传开始/续传：预分配临时文件，记录各段进度"""
    p = safe(root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + TMP
    with _range_lock(root, rel):
        if not os.path.isfile(tmp):
            with open(tmp, "wb") as f:
                f.truncate(total)
        _save_ranges(tmp, total, digest, mtime, ranges)


def store_range(root, rel, src, n, start, total, mtime, digest, body_hash=None):
    """接收分段上传的一块，写进临时文件对应位置；全部段完成则校验哈希并落盘。
    返回 (是否全部完成, 已收字节数)"""
    if n < 0 or start < 0 or start + n > total:
        raise ValueError("非法传输参数")
    p = safe(root, rel)
    tmp = p + TMP
    written = 0
    bh = hashlib.sha256() if body_hash else None
    with open(tmp, "r+b", buffering=0) as f:
        f.seek(start)
        left = n
        buf = bytearray()
        while left > 0:
            b = src.read1(min(LOCAL_BLOCK, left)) if hasattr(src, "read1") else src.read(min(LOCAL_BLOCK, left))
            if not b:
                if buf:  # 中断时已收到的也落盘，续传少传一点
                    f.write(buf)
                    written += len(buf)
                raise IOError("连接中断")
            buf += b
            if bh:
                bh.update(b)
            left -= len(b)
            if len(buf) >= (8 << 20) or left == 0:  # 攒满 8MB 再落盘，避免小块随机写
                f.write(buf)
                written += len(buf)
                buf.clear()
            if written % (8 << 20) < LOCAL_BLOCK and left > 0:
                # 每收满约 8MB 记一次段进度：长连接中断后也能从这里续
                with _range_lock(root, rel):
                    try:
                        with open(tmp + ".json", encoding="utf-8") as mf:
                            meta = json.load(mf)
                        for r in meta["ranges"]:
                            if r[0] <= start < r[1]:
                                r[2] = max(r[2], start + written - r[0])
                                break
                        _save_ranges(tmp, total, digest, mtime, meta["ranges"])
                    except (OSError, ValueError, KeyError):
                        pass
    if bh and bh.hexdigest() != body_hash:
        with _range_lock(root, rel):  # 这段内容不可信，进度退回段首，下次重传
            try:
                with open(tmp + ".json", encoding="utf-8") as f:
                    ranges = json.load(f)["ranges"]
                for r in ranges:
                    if r[0] <= start < r[1]:
                        r[2] = min(r[2], start - r[0])
                        break
                _save_ranges(tmp, total, digest, mtime, ranges)
            except (OSError, ValueError, KeyError):
                pass
        raise IOError("内容校验失败，传输中被改动，将重新传输")
    with _range_lock(root, rel):
        with open(tmp + ".json", encoding="utf-8") as f:
            meta = json.load(f)
        ranges = meta["ranges"]
        for r in ranges:
            if r[0] <= start < r[1]:
                r[2] = max(r[2], start + n - r[0])
                break
        have = sum(r[2] for r in ranges)
        if have < total:
            _save_ranges(tmp, total, digest, mtime, ranges)
            return False, have
        if digest:
            h = hashlib.blake2b(digest_size=16)
            _hash_partial(tmp, h)
            if h.hexdigest() != digest:
                _clean_partial(tmp)
                raise IOError("哈希校验失败，文件已损坏或传输中被改动，将重新传输")
        _finalize_tmp(root, rel, p, tmp, mtime)
        return True, have


LOCAL_BLOCK = 4 << 20       # 本地复制缓冲区 4MB
PIPELINE_MIN = 32 << 20     # 本地大文件走读写流水线的门槛


def local_copy(src_root, dst_root, rel, mtime, stop, total, digest, have, cb):
    """本地文件夹之间的快速复制（借 FastCopy 的思路）：
    大文件读写流水线（读线程+写线程重叠、4MB 缓冲、哈希在读线程里顺手算）；
    小文件简单循环；无哈希时走系统原生复制（Windows CopyFile2 / Linux sendfile）。
    断点续传、停止保留残片、传完哈希校验与网络传输一致。cb(n) 报告已写字节。"""
    src_p = safe(src_root, rel)
    p, tmp = _prepare_tmp(dst_root, rel, have, total, digest, mtime)
    if digest is None and have == 0:
        shutil.copyfile(src_p, tmp)
        cb(total)
        _finalize_tmp(dst_root, rel, p, tmp, mtime)
        return
    h = hashlib.blake2b(digest_size=16) if digest else None
    if h and have:
        _hash_partial(tmp, h)
    left = total - have
    if left >= PIPELINE_MIN:
        q = queue.Queue(maxsize=3)
        abort, err = threading.Event(), []

        def reader():
            try:
                with open(src_p, "rb") as fi:
                    fi.seek(have)
                    remain = left
                    while remain > 0 and not abort.is_set():
                        b = fi.read(min(LOCAL_BLOCK, remain))
                        if not b:
                            raise IOError("源文件在复制中变小了")
                        if h:
                            h.update(b)
                        remain -= len(b)
                        while not abort.is_set():
                            try:
                                q.put(b, timeout=0.1)
                                break
                            except queue.Full:
                                continue
            except BaseException as e:
                err.append(e)
            finally:
                q.put(None)
        t = threading.Thread(target=reader, daemon=True)
        t.start()
        try:
            with open(tmp, "ab" if have else "wb") as fo:
                while True:
                    b = q.get()
                    if b is None:
                        break
                    if stop.is_set():
                        raise InterruptedError("已停止")
                    fo.write(b)
                    cb(len(b))
        except BaseException:
            abort.set()
            t.join()
            raise
        t.join()
        if err:
            raise err[0]
    else:
        with open(src_p, "rb") as fi, open(tmp, "ab" if have else "wb") as fo:
            fi.seek(have)
            remain = left
            while remain > 0:
                if stop.is_set():
                    raise InterruptedError("已停止")
                b = fi.read(min(LOCAL_BLOCK, remain))
                if not b:
                    raise IOError("源文件在复制中变小了")
                fo.write(b)
                if h:
                    h.update(b)
                cb(len(b))
                remain -= len(b)
    if h and h.hexdigest() != digest:
        _clean_partial(tmp)
        raise IOError("哈希校验失败，文件已损坏或复制中被改动，将重新传输")
    _finalize_tmp(dst_root, rel, p, tmp, mtime)


# ---------- 进度与速度 ----------
def hsize(n):
    n = float(n)
    for u in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or u == "TB":
            return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}"
        n /= 1024


def fmt_time(sec):
    m, s = divmod(int(sec), 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


class Meter:
    """线程安全的进度统计：总量、已传、正在传的文件"""

    def __init__(self):
        self.lock = threading.Lock()
        self.running, self.summary = False, ""
        self.files = self.fdone = self.total = self.done = 0
        self.active, self.t0 = collections.OrderedDict(), time.time()

    def begin(self, files, total):
        with self.lock:
            self.files, self.fdone, self.total, self.done = files, 0, total, 0
            self.active, self.t0, self.running, self.summary = collections.OrderedDict(), time.time(), True, ""

    def start(self, rel, size):
        with self.lock:
            self.active[rel] = [0, size]

    def add(self, rel, n):
        with self.lock:
            self.done += n
            a = self.active.get(rel)
            if a:
                a[0] += n

    def finish(self, rel):
        with self.lock:
            self.active.pop(rel, None)
            self.fdone += 1

    def end(self, msg):
        with self.lock:
            self.running, self.summary = False, msg

    def snap(self):
        with self.lock:
            return dict(running=self.running, summary=self.summary, files=self.files, fdone=self.fdone,
                        total=self.total, done=self.done, t0=self.t0,
                        active=[(r, d, s) for r, (d, s) in list(self.active.items())[:8]])


class Speed:
    """最近 2 秒的实时速度"""

    def __init__(self):
        self.h = collections.deque()

    def update(self, done):
        now = time.time()
        self.h.append((now, done))
        while len(self.h) > 1 and now - self.h[0][0] > 2.0:
            self.h.popleft()
        t0, d0 = self.h[0]
        return max(0.0, (done - d0) / (now - t0)) if now - t0 > 0.1 else 0.0


def progress_text(s, v):
    total, done = s["total"], s["done"]
    eta = fmt_time((total - done) / v) if v > 1024 and total > done else "--:--"
    return f"文件 {s['fdone']}/{s['files']}  ·  {hsize(done)} / {hsize(total)}  ·  {hsize(v)}/s  ·  剩余 {eta}"


class Counting:
    """包装读取流：统计字节数，并支持随时中止"""

    def __init__(self, f, cb, stop=None):
        self.f, self.cb, self.stop = f, cb, stop

    def read(self, n=-1):
        if self.stop is not None and self.stop.is_set():
            raise InterruptedError("已停止")
        b = self.f.read(n)
        if b:
            self.cb(len(b))
        return b


# ---------- 后端：本地文件夹 / 远程设备 ----------
class DirBackend:
    def __init__(self, root, use_hash=True):
        self.root, self.use_hash = root, use_hash
        self._id = None

    @property
    def id(self):
        if self._id is None:
            fid = folder_id(self.root)
            self._id = f"dir:{fid}" if fid else f"dir:{os.path.abspath(self.root)}"
        return self._id

    def manifest(self):
        return scan(self.root, self.use_hash)

    def get(self, rel, offset=0):
        """返回 (流, 剩余字节数, 实际起始位置)；源文件变小了就从头给"""
        p = safe(self.root, rel)
        size = os.path.getsize(p)
        if offset > size:
            offset = 0
        f = open(p, "rb")
        f.seek(offset)
        return f, size - offset, offset

    def put(self, rel, src, n, mtime, offset=0, total=None, digest=None):
        store(self.root, rel, src, n, mtime, offset, total, digest)

    def partial(self, rel, total, digest, mtime):
        return partial_info(self.root, rel, total, digest, mtime)

    def dirs(self):
        return scan_dirs(self.root)

    def mkdir(self, rel):
        os.makedirs(safe(self.root, rel), exist_ok=True)

    def rmdir(self, rel):
        os.rmdir(safe(self.root, rel))  # 只删空目录，非空会报错由调用方忽略

    def delete(self, rel):
        trash(self.root, rel)

    def close(self):
        pass


class FastConn(http.client.HTTPConnection):
    def connect(self):
        super().connect()
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)


class _Resp:
    """下载流：没读完就关闭时丢弃连接，避免长连接状态错乱"""

    def __init__(self, r, n, drop):
        self.r, self.left, self.drop = r, n, drop

    def read(self, n=-1):
        b = self.r.read(n)
        self.left -= len(b)
        return b

    def close(self):
        if self.left > 0:
            self.drop()


class _RawStream:
    """裸 socket 下载流：read 直接 recv，绕开 http.client 的缓冲层"""
    def __init__(self, sock, left, buf=b""):
        self.sock, self.left, self.buf = sock, left, buf

    def read(self, n=-1):
        if self.buf:
            b, self.buf = self.buf[:n], self.buf[n:]
            self.left -= len(b)
            return b
        if self.left <= 0:
            return b""
        b = self.sock.recv(min(n, self.left))
        self.left -= len(b)
        return b

    def read_into(self, view):
        """直接 recv 进调用方的缓冲（memoryview），零复制；返回字节数"""
        if self.buf:
            n = min(len(view), len(self.buf))
            view[:n] = self.buf[:n]
            self.buf = self.buf[n:]
            self.left -= n
            return n
        if self.left <= 0:
            return 0
        n = self.sock.recv_into(view[:min(len(view), self.left)])
        self.left -= n
        return n

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


class HttpBackend:
    """HTTP/1.1 长连接；每个线程一条连接，支持并发传输"""

    def __init__(self, host, port, key=DEFAULT_KEY, use_hash=True):
        self.host, self.port, self.key, self.use_hash = host, int(port), key or DEFAULT_KEY, use_hash
        self.tl = threading.local()
        self._id = None

    @property
    def id(self):
        """对方文件夹的固定 ID（IP 变了基准状态也能对上）；对方是 v1.4 没有 /id 时退回 IP:端口"""
        if self._id is None:
            try:
                self._id = "http:" + json.loads(self._req("GET", "/id").read())["id"]
            except RuntimeError as e:
                if str(e) != "HTTP 404":
                    raise
                self._id = f"http:{self.host}:{self.port}"
        return self._id

    def _drop(self):
        c = getattr(self.tl, "c", None)
        self.tl.c = None
        if c:
            try:
                c.close()
            except Exception:
                pass

    close = _drop

    def _req(self, method, path, body=None, extra=None, timeout=180, ok=(200,)):
        h = _sign(self.key, method, path, _body_tag(body, extra))  # 口令本身不上网，只发送签名
        h.update({k: v for k, v in (extra or {}).items() if k != "X-Body"})
        c = getattr(self.tl, "c", None)
        if c is None:
            c = self.tl.c = FastConn(self.host, self.port, timeout=timeout)
            c.blocksize = BLOCK
        elif c.sock is not None:
            c.sock.settimeout(timeout)
        try:
            c.request(method, path, body=body, headers=h)
            r = c.getresponse()
        except BaseException:
            self._drop()
            raise
        if r.status not in ok:
            reason, code = r.reason, r.status
            self._drop()
            if code == 403:
                raise RuntimeError("口令不一致，或两台电脑系统时间相差超过 5 分钟")
            if code == 409:
                raise ResumeMismatch("续传位置对不上")
            raise RuntimeError(f"HTTP {code}")
        return r

    def manifest(self):
        # 对方第一次算哈希可能要读完整个文件夹，给足等待时间；hash=0 表示这次不用哈希（对方 v1.4 会忽略）
        path = "/manifest" if self.use_hash else "/manifest?hash=0"
        return json.loads(self._req("GET", path, timeout=1800).read())

    def get(self, rel, offset=0, end=None):
        """返回 (流, 剩余字节数, 实际起始位置)。对方是旧版会忽略 Range 返回整个文件，实际位置为 0"""
        extra = {"Range": f"bytes={offset}-{'' if end is None else end}"} if offset or end is not None else None
        r = self._req("GET", "/file?p=" + urllib.parse.quote(rel), extra=extra, ok=(200, 206))
        n = int(r.getheader("Content-Length"))
        actual = offset if r.status == 206 else 0
        return _Resp(r, n, self._drop), n, actual

    def get_range(self, rel, start, end):
        """下载 [start, end] 区间（分段并行用）：裸 socket 收发，绕开 http.client 缓冲层。
        对方不支持区间请求时抛 ResumeMismatch。"""
        path = "/file?p=" + urllib.parse.quote(rel)
        sh = _sign(self.key, "GET", path, _body_tag(None, None))
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        # 不手动设收发缓冲：Windows 上手动设会关掉窗口自动调优，反而卡速
        sock.settimeout(180)
        sock.connect((self.host, self.port))
        req = (f"GET {path} HTTP/1.1\r\nHost: {self.host}:{self.port}\r\n"
               f"Range: bytes={start}-{end}\r\nX-Ts: {sh['X-Ts']}\r\nX-Nonce: {sh['X-Nonce']}\r\n"
               f"X-Body: {sh['X-Body']}\r\nX-Sig: {sh['X-Sig']}\r\n"
               f"Connection: close\r\n\r\n")
        sock.sendall(req.encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = sock.recv(65536)
            if not chunk:
                sock.close()
                raise IOError("连接中断")
            buf += chunk
        head, buf = buf.split(b"\r\n\r\n", 1)
        lines = head.decode("iso-8859-1").split("\r\n")
        status = int(lines[0].split()[1])
        length = None
        for line in lines[1:]:
            if line.lower().startswith("content-length:"):
                length = int(line.split(":", 1)[1])
        if status == 403:
            sock.close()
            raise RuntimeError("口令不一致，或两台电脑系统时间相差超过 5 分钟")
        if status != 206 or length != end - start + 1:
            sock.close()
            raise ResumeMismatch("对方不支持分段下载")
        return _RawStream(sock, length, buf)

    def put(self, rel, src, n, mtime, offset=0, total=None, digest=None):
        q = f"/put?p={urllib.parse.quote(rel)}&m={mtime}&off={offset}&total={n if total is None else total}"
        if digest:
            q += f"&h={digest}"
        # 内容标记一律是请求体 sha256：本地文件预读一遍算哈希再倒回；
        # 转发流（不可倒回）先落临时文件，边落边算，发送时不再重复计数
        f = getattr(src, "f", src)
        tag, spool = None, None
        try:
            pos = f.tell()
            h = hashlib.sha256()
            left = n
            while left > 0:
                b = f.read(min(BLOCK, left))
                if not b:
                    break
                h.update(b)
                left -= len(b)
            f.seek(pos)
            tag = h.hexdigest()
        except (OSError, AttributeError, ValueError):
            spool = tempfile.TemporaryFile()
            h = hashlib.sha256()
            left = n
            while left > 0:
                b = src.read(min(BLOCK, left))
                if not b:
                    break
                spool.write(b)
                h.update(b)
                left -= len(b)
            spool.seek(0)
            tag = h.hexdigest()
        try:
            self._req("PUT", q, spool if spool is not None else src,
                      {"Content-Length": str(n), "X-Body": tag}).read()
        finally:
            if spool is not None:
                spool.close()

    def partial_ranges(self, rel, total, digest, mtime):
        """问对方分段残片各段进度；对方旧版没有接口 -> 抛 ResumeMismatch"""
        q = f"/partial_ranges?p={urllib.parse.quote(rel)}&total={total}&m={mtime}"
        if digest:
            q += f"&h={digest}"
        try:
            return json.loads(self._req("GET", q).read())["ranges"]
        except RuntimeError as e:
            if str(e) == "HTTP 404":
                raise ResumeMismatch("对方不支持分段上传")
            raise

    def put_init(self, rel, total, mtime, digest, ranges):
        q = f"/put_init?p={urllib.parse.quote(rel)}&total={total}&m={mtime}"
        if digest:
            q += f"&h={digest}"
        body = json.dumps({"ranges": ranges}).encode()
        self._req("PUT", q, io.BytesIO(body), {"Content-Length": str(len(body))}).read()

    def put_range_stream(self, rel, start, length, total, mtime, digest, fi, stop, cb):
        """裸 socket 长连接流式发一整段（不每块新建连接，避免握手+慢启动反复）"""
        path = (f"/put_range?p={urllib.parse.quote(rel)}&start={start}"
                f"&total={total}&m={mtime}")
        if digest:
            path += f"&h={digest}"
        pos = fi.tell()  # 预读本段算请求体哈希，再倒回发送
        h = hashlib.sha256()
        left = length
        while left > 0:
            b = fi.read(min(BLOCK, left))
            if not b:
                break
            h.update(b)
            left -= len(b)
        fi.seek(pos)
        sh = _sign(self.key, "PUT", path, h.hexdigest())
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.settimeout(180)
        sock.connect((self.host, self.port))
        head = (f"PUT {path} HTTP/1.1\r\nHost: {self.host}:{self.port}\r\n"
                f"Content-Length: {length}\r\nX-Ts: {sh['X-Ts']}\r\nX-Nonce: {sh['X-Nonce']}\r\n"
                f"X-Body: {sh['X-Body']}\r\nX-Sig: {sh['X-Sig']}\r\n"
                f"Connection: close\r\n\r\n")
        sock.sendall(head.encode())
        left = length
        while left > 0:
            if stop.is_set():
                sock.close()
                raise InterruptedError("已停止")
            data = fi.read(min(NET_BLOCK, left))
            if not data:
                sock.close()
                raise IOError("源文件读取失败")
            sock.sendall(data)
            left -= len(data)
            cb(len(data))
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = sock.recv(65536)
            if not chunk:
                break
            buf += chunk
        head, body = buf.split(b"\r\n\r\n", 1)
        length = 0
        for line in head.decode("iso-8859-1").split("\r\n")[1:]:
            if line.lower().startswith("content-length:"):
                length = int(line.split(":", 1)[1])
        while len(body) < length:
            chunk = sock.recv(65536)
            if not chunk:
                break
            body += chunk
        sock.close()
        buf = head + b"\r\n\r\n" + body
        if b" 200 " not in buf.split(b"\r\n")[0]:
            raise IOError("分段上传被对方拒绝：" + buf.split(b"\r\n")[0].decode("iso-8859-1", "replace"))
        return json.loads(buf.split(b"\r\n\r\n", 1)[1])["done"]

    def partial(self, rel, total, digest, mtime):
        """问对方已收到多少字节；对方是旧版没有这个接口 -> 0（全量上传）"""
        q = f"/partial?p={urllib.parse.quote(rel)}&total={total}&m={mtime}"
        if digest:
            q += f"&h={digest}"
        try:
            return int(json.loads(self._req("GET", q).read())["have"])
        except RuntimeError as e:
            if str(e) == "HTTP 404":
                return 0
            raise

    def dirs(self):
        try:
            return json.loads(self._req("GET", "/dirs").read())
        except RuntimeError as e:
            if str(e) == "HTTP 404":  # 对方旧版不支持空目录同步
                return []
            raise

    def mkdir(self, rel):
        self._req("PUT", "/mkdir?p=" + urllib.parse.quote(rel), b"", {"Content-Length": "0"}).read()

    def rmdir(self, rel):
        self._req("DELETE", "/rmdir?p=" + urllib.parse.quote(rel)).read()

    def delete(self, rel):
        self._req("DELETE", "/del?p=" + urllib.parse.quote(rel)).read()


def open_peer(folder, peer, key=DEFAULT_KEY, use_hash=True):
    """peer 是已存在的文件夹 -> 本地模式；否则当作 IP[:端口]"""
    peer = peer.strip()
    if os.path.isdir(peer):
        a, b = os.path.abspath(folder), os.path.abspath(peer)
        if a == b or b.startswith(a + os.sep) or a.startswith(b + os.sep):
            raise RuntimeError("两个文件夹不能相同，也不能互相包含")
        return DirBackend(b, use_hash)
    if not peer:
        raise RuntimeError("请先选择对方设备或文件夹")
    host, _, port = peer.split()[-1].partition(":")
    return HttpBackend(host, int(port or HTTP_PORT), key or DEFAULT_KEY, use_hash)


# ---------- 服务端 ----------
class Handler(BaseHTTPRequestHandler):
    root, key = ".", DEFAULT_KEY
    mode = "two"  # two 双向 / push 本机是主（对方只能拉，不能写本机）/ pull 对方是主（对方只能写，不能拉）
    only = ()  # 非空时服务端只暴露/接受匹配的文件（如 *.sh），与菜单脚本的“仅同步”配合
    protocol_version = "HTTP/1.1"  # 长连接
    disable_nagle_algorithm = True
    timeout = 300


    def log_message(self, *a):
        pass

    _nonces = {}  # 已用随机数 -> 过期时间，防抓包重放（5 分钟窗口内只认一次）
    _nonce_lock = threading.Lock()

    def _ok(self):
        ts = self.headers.get("X-Ts", "")
        nonce = self.headers.get("X-Nonce", "")
        body_tag = self.headers.get("X-Body", "")
        sig = self.headers.get("X-Sig", "")
        want = hmac.new((self.key or DEFAULT_KEY).encode(),
                        f"{ts}|{nonce}|{self.command}|{self.path}|{body_tag}".encode(),
                        "sha256").hexdigest()
        if not (ts.isdigit() and nonce and abs(time.time() - int(ts)) < 300
                and hmac.compare_digest(sig, want)):
            self.send_error(403, "bad key")
            return None
        if self.command == "PUT" and not re.fullmatch(r"[0-9a-f]{64}", body_tag):
            self.send_error(403, "body hash required")
            return None
        now = time.time()
        with Handler._nonce_lock:
            for k in [k for k, exp in Handler._nonces.items() if exp < now]:
                del Handler._nonces[k]
            if nonce in Handler._nonces or len(Handler._nonces) > 100000:
                self.send_error(403, "replay")
                return None
            Handler._nonces[nonce] = now + 300
        u = urllib.parse.urlparse(self.path)
        return u.path, urllib.parse.parse_qs(u.query)

    def _done(self):
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        r = self._ok()
        if not r:
            return
        path, q = r
        if path == "/id":
            b = json.dumps({"id": folder_id(self.root) or f"srv:{socket.gethostname()}"}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
        elif path == "/speed":  # 内置测速：发内存数据，不读盘
            n = max(0, min(int(q.get("n", ["0"])[0]), 4 << 30))
            self.send_response(200)
            self.send_header("Content-Length", str(n))
            self.end_headers()
            block = bytes(LOCAL_BLOCK)
            while n > 0:
                b = block if n >= len(block) else block[:n]
                self.connection.sendall(b)
                n -= len(b)
        elif path == "/manifest":
            m = scan(self.root, q.get("hash", ["1"])[0] != "0")
            if self.only:
                m = {k: v for k, v in m.items() if ignored(k, self.only)}
            b = json.dumps(m).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
        elif path == "/dirs":  # 空目录同步：子目录清单
            b = json.dumps(scan_dirs(self.root)).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
        elif path == "/partial":  # 上传续传：告诉对方已收到多少字节
            try:
                have = partial_info(self.root, q["p"][0], int(q["total"][0]),
                                    q.get("h", [None])[0], int(q["m"][0]))
            except Exception:
                return self.send_error(400)
            b = json.dumps({"have": have}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
        elif path == "/partial_ranges":  # 分段上传续传：告诉对方各段进度
            try:
                rel = q["p"][0]
                ranges = _ranges_meta(self.root, rel, int(q["total"][0]),
                                      q.get("h", [None])[0], int(q["m"][0]))
            except Exception:
                return self.send_error(400)
            b = json.dumps({"ranges": ranges}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
        elif path == "/file":
            if self.mode == "pull":  # 对方是主：不许对方从本机下载
                return self.send_error(405)
            if self.only and not ignored(q.get("p", [""])[0], self.only):
                return self.send_error(405)
            if default_excluded(q.get("p", [""])[0]):  # 默认不同步的文件不许直接下载
                return self.send_error(405)
            try:
                p = safe(self.root, q["p"][0])
            except Exception:
                return self.send_error(400)
            if not os.path.isfile(p):
                return self.send_error(404)
            with open(p, "rb", buffering=0) as f:  # 直读，绕开 Python 缓冲层
                size = os.fstat(f.fileno()).st_size
                offset, end = 0, size - 1
                m = re.match(r"bytes=(\d+)-(\d*)$", self.headers.get("Range", ""))
                if m:
                    offset = int(m.group(1))
                    if m.group(2):
                        end = min(int(m.group(2)), size - 1)
                    if offset > end:
                        return self.send_error(416)
                length = max(0, end - offset + 1)
                self.send_response(206 if m else 200)
                self.send_header("Content-Length", str(length))
                if m:
                    self.send_header("Content-Range", f"bytes {offset}-{end}/{size}")
                self.end_headers()
                if length:
                    # 手动大块发送（与 /speed 同一路径）。不用 os.sendfile：
                    # 实测有的机器上 sendfile 发约 68KB 就断连接，手动 sendall 同链路 21.5MB/s 正常。
                    f.seek(offset)
                    left = length
                    try:
                        while left > 0:
                            b = f.read(min(BLOCK, left))
                            if not b:
                                break
                            self.connection.sendall(b)
                            left -= len(b)
                    except OSError as e:
                        print(tr(f"发送 {q.get('p', [''])[0]} 中断（还剩 {left} 字节）：{e}"), flush=True)
                        raise
        else:
            self.send_error(404)

    def do_PUT(self):
        r = self._ok()
        if not r:
            return
        path, q = r
        if self.mode == "push" and path != "/speedup":  # 本机是主：不许对方写本机
            return self.send_error(405)
        if self.only and path in ("/put", "/put_init", "/put_range") \
                and not ignored(q.get("p", [""])[0], self.only):
            return self.send_error(405)
        if path in ("/put", "/put_init", "/put_range", "/mkdir") \
                and default_excluded(q.get("p", [""])[0]):  # 默认不同步的文件不许写入/覆盖
            return self.send_error(405)
        try:
            if path == "/mkdir":
                os.makedirs(safe(self.root, q["p"][0]), exist_ok=True)
            elif path == "/speedup":  # 内置测速（上传）：收数据丢弃，不写盘
                n = int(self.headers["Content-Length"])
                left = n
                bh = hashlib.sha256()
                while left > 0:
                    b = self.rfile.read1(min(LOCAL_BLOCK, left))
                    if not b:
                        break
                    bh.update(b)
                    left -= len(b)
                if bh.hexdigest() != self.headers.get("X-Body", ""):
                    return self.send_error(403, "body mismatch")
            elif path == "/put_init":
                n = int(self.headers["Content-Length"])
                raw = self.rfile.read(n)
                if hashlib.sha256(raw).hexdigest() != self.headers.get("X-Body", ""):
                    return self.send_error(403, "body mismatch")
                body = json.loads(raw)
                put_init(self.root, q["p"][0], int(q["total"][0]), int(q["m"][0]),
                         q.get("h", [None])[0], [list(r) for r in body["ranges"]])
            elif path == "/put_range":
                n = int(self.headers["Content-Length"])
                done, have = store_range(self.root, q["p"][0], self.rfile, n,
                                         int(q["start"][0]), int(q["total"][0]),
                                         int(q["m"][0]), q.get("h", [None])[0],
                                         body_hash=self.headers.get("X-Body", ""))
                b = json.dumps({"done": done, "have": have}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)
                return
            elif path == "/put":
                n = int(self.headers["Content-Length"])
                mtime = int(q["m"][0])
                if n < 0 or not 0 <= mtime <= 4102444800:
                    raise ValueError("非法参数")
                store(self.root, q["p"][0], self.rfile, n, mtime,
                      int(q.get("off", ["0"])[0]),
                      int(q["total"][0]) if "total" in q else None,
                      q.get("h", [None])[0],
                      body_hash=self.headers.get("X-Body", ""))
            else:
                return self.send_error(404)
        except ResumeMismatch:
            return self.send_error(409)
        except Exception:
            return self.send_error(400)
        self._done()

    def do_DELETE(self):
        r = self._ok()
        if not r:
            return
        path, q = r
        if self.mode == "push":  # 本机是主：不许对方删本机文件
            return self.send_error(405)
        if self.only and path == "/del" and not ignored(q.get("p", [""])[0], self.only):
            return self.send_error(405)
        if path in ("/del", "/rmdir") and default_excluded(q.get("p", [""])[0]):
            return self.send_error(405)  # 默认不同步的文件不许删除
        try:
            if path == "/rmdir":
                os.rmdir(safe(self.root, q["p"][0]))  # 只删空目录
            elif path == "/del":
                trash(self.root, q["p"][0])
            else:
                return self.send_error(404)
        except Exception:
            return self.send_error(400)
        self._done()


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64

    def handle_error(self, request, client_address):  # 对方中途断开很常见，不必报错
        pass


def start_server(root, key=DEFAULT_KEY, port=HTTP_PORT, mode="two", only=()):
    Handler.root, Handler.key, Handler.mode, Handler.only = root, key or DEFAULT_KEY, mode, tuple(only)
    srv = Server(("", port), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


# ---------- 设备发现（UDP 广播） ----------
def start_responder(port=HTTP_PORT):
    def run():
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("", DISC_PORT))
        except OSError:
            return
        while True:
            data, addr = s.recvfrom(1024)
            if data == b"LANSYNC?":
                msg = json.dumps({"id": MY_ID, "name": socket.gethostname(), "port": port})
                s.sendto(msg.encode(), addr)
    threading.Thread(target=run, daemon=True).start()


def discover(wait=1.5):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    s.settimeout(0.3)
    try:
        s.sendto(b"LANSYNC?", ("255.255.255.255", DISC_PORT))
    except OSError:
        return []  # 广播被防火墙/网络拦住：当作没搜到，不抛异常
    found, end = {}, time.time() + wait
    while time.time() < end:
        try:
            data, addr = s.recvfrom(1024)
            info = json.loads(data)
            if info["id"] != MY_ID:
                found[info["id"]] = (info["name"], addr[0], info["port"])
        except (socket.timeout, ValueError, KeyError):
            pass
    return list(found.values())


# ---------- 同步基准（上次同步成功时的共同版本，用于冲突检测） ----------
_state_lock = threading.Lock()


def _state_paths():
    # 新位置 ~/.lsync/ 优先；旧位置（程序旁边）只读兼容，保存时写新位置
    paths = [os.path.join(base_dir(), "lansync_state.json"),
             os.path.join(_program_dir(), "lansync_state.json")]
    return list(dict.fromkeys(paths))


def load_baseline(pair):
    for p in _state_paths():
        try:
            with open(p, encoding="utf-8") as f:
                files = json.load(f)["pairs"][pair]["files"]
            return {k: v for k, v in files.items() if isinstance(v, list) and len(v) >= 2}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return {}


def save_baseline(pair, files):
    with _state_lock:
        for p in _state_paths():
            try:
                try:
                    with open(p, encoding="utf-8") as f:
                        d = json.load(f)
                    if not isinstance(d, dict) or not isinstance(d.get("pairs"), dict):
                        d = {"pairs": {}}
                except (OSError, ValueError):
                    d = {"pairs": {}}
                d["pairs"][pair] = {"updated": time.strftime("%Y-%m-%d %H:%M:%S"), "files": files}
                os.makedirs(os.path.dirname(p), exist_ok=True)
                tmp = p + TMP
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(d, f, ensure_ascii=False)
                os.replace(tmp, p)
                return
            except OSError:
                continue  # 程序目录不可写（如 Program Files）：退到用户目录


# ---------- 同步逻辑 ----------
# 清单条目: [大小, 修改时间(秒), 哈希或 None]（v1.4 只有前两项）
def _hash(e):
    return e[2] if e and len(e) > 2 else None


def same_content(x, y):
    """两边内容是否相同：都有哈希就比哈希（修改时间不同也算相同，不必重传）；
    没哈希（旧版/关闭哈希）退回大小+修改时间。"""
    if x[0] != y[0]:
        return False
    hx, hy = _hash(x), _hash(y)
    if hx and hy:
        return hx == hy
    return abs(x[1] - y[1]) <= TOL


def _changed(e, base):
    """相对上次同步的共同版本，这个文件改过没有"""
    he, hb = _hash(e), _hash(base)
    if he and hb:
        return he != hb or e[0] != base[0]
    return e[0] != base[0] or abs(e[1] - base[1]) > TOL


# mode: "two" 双向 | "a2b" 以 A(本机)为主 | "b2a" 以 B(对方)为主
# base: 上次同步成功时的共同版本 {rel: 条目}，没有基准时传 {}
def plan(ma, mb, mode, delete, base=None):
    base = base or {}
    acts = []
    for rel in sorted(set(ma) | set(mb)):
        x, y = ma.get(rel), mb.get(rel)
        if x and y and same_content(x, y):
            continue  # 相同
        if mode == "two":
            if x and y:
                b = base.get(rel)
                if b:
                    cx, cy = _changed(x, b), _changed(y, b)
                    if cx and cy:
                        acts.append(("conflict", rel))  # 两边都改过：谁也不覆盖谁
                    elif cx:
                        acts.append(("up", rel))
                    elif cy:
                        acts.append(("down", rel))
                    elif abs(x[1] - y[1]) <= TOL:
                        acts.append(("conflict", rel))
                    else:
                        acts.append(("down" if y[1] > x[1] else "up", rel))
                elif abs(x[1] - y[1]) <= TOL:
                    acts.append(("conflict", rel))  # 首次同步、时间相同、内容不同：判不出新旧
                else:
                    acts.append(("down" if y[1] > x[1] else "up", rel))
            elif x:
                acts.append(("up", rel))
            else:
                acts.append(("down", rel))
        elif mode == "a2b":
            if x:
                acts.append(("up", rel))
            elif delete:
                acts.append(("del_b", rel))
        else:
            if y:
                acts.append(("down", rel))
            elif delete:
                acts.append(("del_a", rel))
    return acts


LABEL = {"down": "↓ 下载", "up": "↑ 上传", "del_a": "✖ 删除本机", "del_b": "✖ 删除对方",
         "conflict": "⚠ 冲突(两边都改过或判不出新旧，已跳过)"}


def preview_lines(mkdir_jobs, acts, rmdir_jobs):
    """预览逐项一行：文件名 + 动作符号（↑上传 ↓下载 ✖删除 ⚠冲突 ＋新建目录 －删除空目录），
    时间戳由日志统一加。不写"上传/下载"字样，保持紧凑。"""
    sym = {"up": "↑", "down": "↓", "del_a": "✖", "del_b": "✖", "conflict": "⚠"}
    lines = [f"预 {rel} ＋" for _, rel in mkdir_jobs]
    lines += [f"预 {rel} {sym[act]}" for act, rel in acts]
    lines += [f"预 {rel} －" for _, rel in rmdir_jobs]
    return lines


PARALLEL_MIN = 10 << 20  # 大文件分段并行下载门槛
CHUNK = 48 << 10  # 弱链路小块续传：有的链路单次请求传约 68KB 就断，断过一次后改 48KB 一块一块传
NET_BLOCK = 8 << 20  # 分段下载每段缓冲：攒满再落盘，减少随机写


def _ranges_meta(root, rel, total, digest, mtime):
    """读分段残片记录；没有/对不上返回 None"""
    tmp = safe(root, rel) + TMP
    try:
        with open(tmp + ".json", encoding="utf-8") as f:
            meta = json.load(f)
        if not _partial_match(meta, total, digest, mtime) or not meta.get("ranges"):
            return None
        if not os.path.isfile(tmp):
            return None
        return [list(r) for r in meta["ranges"]]
    except (OSError, ValueError, TypeError, IndexError):
        return None


def parallel_download(src, dst_root, rel, mtime, stop, total, digest, segments, cb):
    """大文件多连接分段下载（像 IDM 那样）：拆成多段并行拉，各段写进同一临时文件的对应位置。
    残片记录各段进度，中断/停止后下次只补没下完的段。返回开始前已有的字节数。"""
    p = safe(dst_root, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + TMP
    ranges = _ranges_meta(dst_root, rel, total, digest, mtime)
    if ranges is None:
        have_old = partial_info(dst_root, rel, total, digest, mtime)  # 旧式前缀残片转成分段进度
        seg = -(-total // segments)
        ranges = []
        start = 0
        while start < total:
            end = min(total, start + seg)
            ranges.append([start, end, max(0, min(end - start, have_old - start))])
            start = end
    # 续传时把没下完的段再切细，凑够目标段数（旧残片段数少时也能提速）
    while len(ranges) < segments:
        cand = max(ranges, key=lambda r: r[1] - r[0] - r[2])
        remain = cand[1] - cand[0] - cand[2]
        if remain < 8 << 20:
            break
        mid = cand[0] + cand[2] + remain // 2
        ranges.append([mid, cand[1], 0])
        cand[1] = mid
    ranges.sort()
    have_before = sum(r[2] for r in ranges)
    lock = threading.Lock()
    last_save = [0.0]

    def save(force=False):
        if not force and time.time() - last_save[0] <= 2:
            return
        with lock:
            now = time.time()
            if force or now - last_save[0] > 2:
                last_save[0] = now
                with open(tmp + ".json", "w", encoding="utf-8") as f:
                    json.dump({"total": total, "hash": digest, "mtime": mtime,
                               "ranges": ranges}, f)
    with open(tmp, "r+b" if os.path.exists(tmp) else "w+b") as f:
        f.truncate(total)  # 预分配，各段按位置写入
    save(force=True)
    errs = []

    def worker(r):
        start, end, done = r
        try:
            with open(tmp, "r+b", buffering=0) as fo:  # 直写，绕开 Python 缓冲层
                while done < end - start:
                    if stop.is_set():
                        raise InterruptedError("已停止")
                    stream = src.get_range(rel, start + done, end - 1)
                    buf = bytearray(NET_BLOCK)
                    view = memoryview(buf)
                    filled = 0
                    try:
                        fo.seek(start + done)
                        while done + filled < end - start:
                            if stop.is_set():
                                raise InterruptedError("已停止")
                            want = min(NET_BLOCK - filled, end - start - done - filled)
                            n = stream.read_into(view[filled:filled + want])
                            if not n:
                                raise IOError("连接中断")
                            filled += n
                            if filled >= NET_BLOCK:  # 攒满 8MB 再落盘，避免小块随机写
                                fo.write(view)
                                done += filled
                                r[2] = done
                                cb(filled)
                                filled = 0
                                save()
                    finally:
                        if filled:  # 中断/停止时把已收到的也落盘，续传少传一点
                            fo.write(view[:filled])
                            done += filled
                            r[2] = done
                            cb(filled)
                        stream.close()
            save()
        except BaseException as e:
            r[2] = done
            errs.append(e)
    threads = [threading.Thread(target=worker, args=(r,), daemon=True)
               for r in ranges if r[2] < r[1] - r[0]]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    save(force=True)
    if errs:
        raise errs[0]
    if digest:
        h = hashlib.blake2b(digest_size=16)
        _hash_partial(tmp, h)
        if h.hexdigest() != digest:
            _clean_partial(tmp)
            raise IOError("哈希校验失败，文件已损坏或传输中被改动，将重新传输")
    _finalize_tmp(dst_root, rel, p, tmp, mtime)
    return have_before


def parallel_upload(src_root, dst, rel, mtime, stop, total, digest, segments, cb):
    """大文件多连接分段上传（与分段下载对称）：拆段并行发，对方按位置落盘。
    残片各段进度在对方记录，中断/停止后下次只补没传完的段。返回开始前已传字节数。"""
    ranges = dst.partial_ranges(rel, total, digest, mtime)
    if ranges is None:
        seg = -(-total // segments)
        ranges = []
        start = 0
        while start < total:
            end = min(total, start + seg)
            ranges.append([start, end, 0])
            start = end
    while len(ranges) < segments:  # 续传时把没传完的段切细，凑够段数
        cand = max(ranges, key=lambda r: r[1] - r[0] - r[2])
        remain = cand[1] - cand[0] - cand[2]
        if remain < 8 << 20:
            break
        mid = cand[0] + cand[2] + remain // 2
        ranges.append([mid, cand[1], 0])
        cand[1] = mid
    ranges.sort()
    have_before = sum(r[2] for r in ranges)
    dst.put_init(rel, total, mtime, digest, ranges)
    src_p = safe(src_root, rel)
    errs = []

    def worker(r):
        start, end, done = r
        try:
            with open(src_p, "rb", buffering=0) as fi:
                fi.seek(start + done)
                sent = [0]

                def cb_seg(n):
                    sent[0] += n
                    r[2] = done + sent[0]
                    cb(n)
                dst.put_range_stream(rel, start + done, end - start - done,
                                     total, mtime, digest, fi, stop, cb_seg)
                done = end - start
                r[2] = done
        except BaseException as e:
            r[2] = done
            errs.append(e)

    threads = [threading.Thread(target=worker, args=(r,), daemon=True)
               for r in ranges if r[2] < r[1] - r[0]]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if errs:
        raise errs[0]
    return have_before


def transfer(src, dst, rel, mtime, meter, stop, total, digest=None, workers=4):
    """传一个文件，支持断点续传。返回续传跳过的字节数（0 表示从头传的）"""
    have = dst.partial(rel, total, digest, mtime)
    if have > total:
        have = 0
    if (isinstance(src, HttpBackend) and isinstance(dst, DirBackend)
            and total >= PARALLEL_MIN and workers > 1):
        got = [have]
        meter.add(rel, have)

        def cb_par(n):
            got[0] += n
            meter.add(rel, n)
        try:
            return parallel_download(src, dst.root, rel, mtime, stop, total, digest,
                                     min(32, workers * 8), cb_par)
        except ResumeMismatch:
            meter.add(rel, -got[0])  # 对方旧版不支持分段：清掉分段残片，退回单连接
            _clean_partial(safe(dst.root, rel) + TMP)
            have = 0
        except BaseException:
            meter.add(rel, -got[0])
            raise
    if (isinstance(src, DirBackend) and isinstance(dst, HttpBackend)
            and total >= PARALLEL_MIN and workers > 1):
        got = [have]
        meter.add(rel, have)

        def cb_up(n):
            got[0] += n
            meter.add(rel, n)
        try:
            return parallel_upload(src.root, dst, rel, mtime, stop, total, digest,
                                   min(32, workers * 8), cb_up)
        except ResumeMismatch:
            meter.add(rel, -got[0])  # 对方旧版不支持分段上传：退回单连接
            have = 0
        except BaseException:
            meter.add(rel, -got[0])
            raise
    if (have > 0 and total - have > CHUNK
            and ((isinstance(src, HttpBackend) and isinstance(dst, DirBackend))
                 or (isinstance(src, DirBackend) and isinstance(dst, HttpBackend)))):
        # 上次传一半断了（弱链路单次请求有字节上限）：这次改小块逐块传，每块一个请求，
        # 块大小压在上限以下，一次传完，不再反复中断重试。正常链路首次传输不走这里，不影响速度。
        got = [have]
        meter.add(rel, have)

        def cb_chunk(n):
            got[0] += n
            meter.add(rel, n)
        try:
            offset = have
            while offset < total:
                if stop.is_set():
                    raise InterruptedError("已停止")
                n = min(CHUNK, total - offset)
                if isinstance(src, HttpBackend):
                    f, size, actual = src.get(rel, offset, offset + n - 1)
                    try:
                        if actual != offset or size != n:
                            raise ResumeMismatch("对方不支持区间请求")
                        dst.put(rel, Counting(f, cb_chunk, stop), size, mtime, offset, total, digest)
                    finally:
                        f.close()
                else:
                    with open(safe(src.root, rel), "rb", buffering=0) as fi:
                        fi.seek(offset)
                        dst.put(rel, Counting(fi, cb_chunk, stop), n, mtime, offset, total, digest)
                offset += n
        except BaseException:
            meter.add(rel, -got[0])
            raise
        return have
    if isinstance(src, DirBackend) and isinstance(dst, DirBackend):
        got = [have]
        meter.add(rel, have)

        def cb_local(n):
            got[0] += n
            meter.add(rel, n)
        try:
            local_copy(src.root, dst.root, rel, mtime, stop, total, digest, have, cb_local)
        except BaseException:
            meter.add(rel, -got[0])
            raise
        return have
    if have == total and total > 0:
        f, size, actual = io.BytesIO(b""), 0, have  # 上次已传完、只差落盘确认
    else:
        f, size, actual = src.get(rel, have)
        if actual != have:  # 对方旧版忽略了 Range / 源文件变了：从实际位置重来
            have = actual
    got = [have]
    meter.add(rel, have)  # 进度把已传部分算进去

    def cb(n):
        got[0] += n
        meter.add(rel, n)
    try:
        dst.put(rel, Counting(f, cb, stop), size, mtime, have, total, digest)
    except BaseException:
        meter.add(rel, -got[0])  # 失败重试前回退已计数的字节（残片保留，重试会续上）
        raise
    finally:
        f.close()
    return have


def sync(a, b, mode="two", delete=False, dry=False, log=print, ignore=(), meter=None, workers=4, stop=None, only=(), pick=None, plan_out=None):
    meter = meter or Meter()
    stop = stop or threading.Event()
    lk = threading.Lock()

    fails, confl = [], []

    def L(m):
        with lk:
            log(tr(m))
            if not dry:
                flog(m)
    ma, mb = a.manifest(), b.manifest()
    # only 非空时只同步匹配的文件（如 *.sh），其余文件两边都不动（也不删除）
    ma = {k: v for k, v in ma.items() if not ignored(k, ignore) and not default_excluded(k)
          and (not only or ignored(k, only))}
    mb = {k: v for k, v in mb.items() if not ignored(k, ignore) and not default_excluded(k)
          and (not only or ignored(k, only))}
    pair = "|".join(sorted([a.id, b.id]))  # 这对文件夹的基准状态（ID 固定，IP/路径变了也对得上）
    base = load_baseline(pair)
    acts = plan(ma, mb, mode, delete, base)
    if pick is not None:  # 只同步预览列表里选中的文件，其余不动
        acts = [(act, rel) for act, rel in acts if rel in pick]
    # 空目录同步：补齐缺的目录；单向+删除时清理从机多余的空目录（非空删不掉，自动跳过）
    if only:  # 仅同步模式：只补齐匹配文件所在的目录，不动其他目录
        da = {"/".join(k.split("/")[:i]) for k in ma for i in range(1, len(k.split("/")))}
        db = {"/".join(k.split("/")[:i]) for k in mb for i in range(1, len(k.split("/")))}
    else:
        da = {d for d in a.dirs() if not ignored(d + "/x", ignore) and not default_excluded(d + "/x")}
        db = {d for d in b.dirs() if not ignored(d + "/x", ignore) and not default_excluded(d + "/x")}
    mkdir_jobs, rmdir_jobs = [], []
    if pick is not None:
        da = {d for d in da if d in pick or any(k.startswith(d + "/") for k in pick)}
        db = {d for d in db if d in pick or any(k.startswith(d + "/") for k in pick)}
    if mode == "two":
        mkdir_jobs = [(b, d) for d in sorted(da - db)] + [(a, d) for d in sorted(db - da)]
    elif mode == "a2b":
        mkdir_jobs = [(b, d) for d in sorted(da - db)]
        if delete:
            rmdir_jobs = [(b, d) for d in sorted(db - da, key=len, reverse=True)]
    else:
        mkdir_jobs = [(a, d) for d in sorted(db - da)]
        if delete:
            rmdir_jobs = [(a, d) for d in sorted(da - db, key=len, reverse=True)]

    def do_dirs(jobs, verb):
        done = 0
        for backend, rel in jobs:
            try:
                (backend.mkdir if verb == "新建" else backend.rmdir)(rel)
                done += 1
            except Exception:
                pass  # 已存在同名文件/目录非空等：跳过，不影响文件同步
        if done:
            L(f"{verb}目录 {done} 个")
        return done

    def build_baseline(results):
        """同步后的共同版本：成功的按新版本记，冲突/失败/被停止的保留旧基准（下次还会报，不会悄悄放行）"""
        nb = {rel: e for rel, e in base.items() if ignored(rel, ignore) or (only and not ignored(rel, only))}
        act_map = {rel: act for act, rel in acts}
        for rel in set(ma) | set(mb):
            act = act_map.get(rel)
            if act is None:
                if rel in ma and rel in mb:  # 两边已相同
                    x, y = ma[rel], mb[rel]
                    nb[rel] = [x[0], max(x[1], y[1]), _hash(x) or _hash(y)]
                # 只在一边且无动作（单向模式从机多余文件）：不是共同版本，不记基准
            elif act == "conflict" or results.get(rel) != "ok":
                if rel in base:
                    nb[rel] = base[rel]
            elif act == "up":
                nb[rel] = [ma[rel][0], ma[rel][1], _hash(ma[rel])]
            elif act == "down":
                nb[rel] = [mb[rel][0], mb[rel][1], _hash(mb[rel])]
            # 删除成功：基准里也不留
        return nb

    if plan_out is not None:  # 预览计划交给界面：可选同步列表
        for backend, rel in mkdir_jobs:  # 文件夹也标方向：建到对方 ↑，建到本机 ↓
            plan_out.append({"act": "up" if backend is b else "down", "rel": rel, "size": 0})
        for act, rel in acts:
            size = (ma if act == "up" else mb).get(rel, [0])[0] if act in ("up", "down") else 0
            plan_out.append({"act": act, "rel": rel, "size": size})
        for backend, rel in rmdir_jobs:
            plan_out.append({"act": "up" if backend is b else "down", "rel": rel, "size": 0})
    if not acts:
        if dry:
            for line in preview_lines(mkdir_jobs, acts, rmdir_jobs):
                L(line)
            msg = "预览：文件已一致" + (f"，另有 {len(mkdir_jobs) + len(rmdir_jobs)} 个目录动作"
                                        if mkdir_jobs or rmdir_jobs else "")
            meter.end(msg)
            return log(msg) or True
        do_dirs(mkdir_jobs, "新建")
        do_dirs(rmdir_jobs, "删除空")
        save_baseline(pair, build_baseline({}))
        meter.end("已经是一致的，无需同步")
        log("已经是一致的，无需同步")
        return True
    flog(f"—— 开始：{'预览' if dry else '同步'}，模式={mode}，删除多余={delete}，并发={workers}，计划 {len(acts)} 项，"
         f"忽略规则={list(ignore)}，仅同步={list(only)} ——")
    total = sum((ma if act == "up" else mb)[rel][0] for act, rel in acts if act in ("up", "down"))
    if dry:
        for line in preview_lines(mkdir_jobs, acts, rmdir_jobs):
            L(line)
        nconf = sum(1 for act, _ in acts if act == "conflict")
        msg = f"预览：共 {len(acts)} 项，需传输 {hsize(total)}" + (f"（⚠冲突 {nconf} 项）" if nconf else "")
        meter.end(msg)
        flog(msg)
        log(msg)
        return not any(act == "conflict" for act, _ in acts)
    do_dirs(mkdir_jobs, "新建")
    jobs = []
    for act, rel in acts:
        if act == "conflict":
            confl.append(rel)
            L(f"{LABEL[act]} {rel}")
        else:
            jobs.append((act, rel))
    meter.begin(len(jobs), total)

    def job(act, rel):
        if stop.is_set():
            return "skip"
        size = (ma if act == "up" else mb).get(rel, [0])[0]
        meter.start(rel, size)
        try:
            for attempt in range(16):  # 弱链路反复断：每次重试都续传已收部分，多给几次机会
                try:
                    have = 0
                    if act == "down":
                        have = transfer(b, a, rel, mb[rel][1], meter, stop, mb[rel][0], _hash(mb[rel]), workers)
                    elif act == "up":
                        have = transfer(a, b, rel, ma[rel][1], meter, stop, ma[rel][0], _hash(ma[rel]), workers)
                    elif act == "del_a":
                        a.delete(rel)
                    else:
                        b.delete(rel)
                    L(f"{LABEL[act]} {rel}" + (f"（续传，跳过已传的 {hsize(have)}）" if have else ""))
                    return "ok"
                except InterruptedError:
                    raise
                except (OSError, http.client.HTTPException) as e:
                    if attempt == 15 or stop.is_set():
                        raise
                    L(f"↻ {rel}：{e}，自动重试 {attempt + 2}/16（续传）")
                    time.sleep(min(1 + attempt // 2, 3))  # 稍等再重连，避免对方/链路还没恢复
        finally:
            meter.finish(rel)

    def run(item):
        try:
            return job(*item)
        except InterruptedError:
            return "skip"
        except Exception as e:
            L(f"✗ 失败 {item[1]}：{e}")
            fails.append(f"{item[1]}：{e}")
            return "fail"

    with ThreadPoolExecutor(max_workers=max(1, int(workers))) as pool:
        res = list(pool.map(run, jobs))
    if not stop.is_set():
        do_dirs(rmdir_jobs, "删除空")
    save_baseline(pair, build_baseline({rel: st for (_, rel), st in zip(jobs, res)}))
    a.close(); b.close()
    secs = max(time.time() - meter.t0, 0.001)
    snap = meter.snap()
    msg = f"{'已停止' if stop.is_set() else '完成'}：成功 {res.count('ok')} 项"
    if res.count("fail"):
        msg += f"，失败 {res.count('fail')} 项"
    if confl:
        msg += f"，冲突跳过 {len(confl)} 项"
    msg += f"，用时 {fmt_time(secs)}"
    if snap["done"]:
        msg += f"，共传输 {hsize(snap['done'])}，平均 {hsize(snap['done'] / secs)}/s"
    meter.end(msg)
    L(msg)
    if fails:  # 失败清单：不用再到几千行日志里翻
        L(f"失败清单（共 {len(fails)} 项" + ("，仅列前 20 项，完整见日志文件" if len(fails) > 20 else "") + "）：")
        for x in fails[:20]:
            L(f"  ✗ {x}")
    if confl:  # 冲突清单：这些文件两边都没动，需要你手动决定保留哪个
        L(f"冲突清单（共 {len(confl)} 项，已跳过）：")
        for x in confl[:20]:
            L(f"  ⚠ {x}")
        L("解决冲突：保留想留的一边，把另一边删掉或改名后再同步；或用单向模式以一边为准。")
    return not fails and not confl and not stop.is_set()


# ---------- 设置记忆 ----------
def _program_dir():
    here = sys.executable if getattr(sys, "frozen", False) else __file__
    return os.path.dirname(os.path.abspath(here))


def base_dir():
    """设置/状态/日志的存放目录：Linux 上统一放 ~/.lsync/（与 lsync 菜单脚本同一文件夹，
    默认不同步），Windows 放程序（exe）旁边；可用环境变量 LANSYNC_HOME 改。"""
    d = os.environ.get("LANSYNC_HOME")
    if d:
        return d
    if sys.platform.startswith("linux"):
        return os.path.join(os.path.expanduser("~"), ".lsync")
    return _program_dir()


def settings_path():
    return os.path.join(base_dir(), "lansync_settings.json")


def log_dir():
    d = os.path.join(base_dir(), "logs")
    try:
        os.makedirs(d, exist_ok=True)
    except OSError:  # 程序目录不可写（如 Program Files）：改放用户目录
        d = os.path.join(os.path.expanduser("~"), ".lansync", "logs")
        os.makedirs(d, exist_ok=True)
    # 旧版日志在程序旁边 logs/：新位置还没有就搬过来，不再散落
    old = os.path.join(_program_dir(), "logs", "lansync.log")
    new = os.path.join(d, "lansync.log")
    if old != new and os.path.isfile(old) and not os.path.exists(new):
        try:
            os.replace(old, new)
        except OSError:
            pass
    return d


_flog = []


class _CappedLogHandler(logging.handlers.RotatingFileHandler):
    """日志到上限就截断重写，不留备份份（RotatingFileHandler backupCount=0 并不会截断）。"""

    def doRollover(self):
        if self.stream:
            self.stream.close()
            self.stream = None
        with open(self.baseFilename, "w", encoding=self.encoding):
            pass
        self.stream = self._open()


def flog(msg):
    """写入日志文件：上限 200K，超过自动截断重写（不留备份份）。口令从不写入。"""
    if not _flog:
        lg = logging.getLogger("lansync")
        lg.propagate = False
        lg.setLevel(logging.INFO)
        try:
            h = _CappedLogHandler(os.path.join(log_dir(), "lansync.log"),
                                  maxBytes=200 * 1024, backupCount=0, encoding="utf-8")
            h.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%Y-%m-%d %H:%M:%S"))
            lg.addHandler(h)
        except OSError:
            lg.addHandler(logging.NullHandler())
        _flog.append(lg)
    _flog[0].info(msg)


def _dpapi(data, protect):
    """Windows DPAPI 加解密（绑定当前用户账号）；非 Windows 或失败返回 None"""
    if sys.platform != "win32":
        return None
    try:
        import base64, ctypes
        from ctypes import wintypes

        class Blob(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]
        buf = ctypes.create_string_buffer(data, len(data))
        blob_in = Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
        blob_out = Blob()
        fn = ctypes.windll.crypt32.CryptProtectData if protect else ctypes.windll.crypt32.CryptUnprotectData
        if not fn(ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)):
            return None
        out = ctypes.string_at(blob_out.pbData, blob_out.cbData)
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)
        return out
    except Exception:
        return None


def protect_key(s):
    if not s or not isinstance(s, str) or s.startswith("dpapi:"):
        return s
    enc = _dpapi(s.encode(), True)
    if enc is None:
        return s  # 非 Windows：保持原样（仅 Windows 上加密）
    import base64
    return "dpapi:" + base64.b64encode(enc).decode()


def unprotect_key(s):
    if not isinstance(s, str) or not s.startswith("dpapi:"):
        return s if isinstance(s, str) else ""
    import base64
    try:
        dec = _dpapi(base64.b64decode(s[6:]), False)
    except Exception:
        dec = None
    return dec.decode() if dec is not None else ""  # 换电脑/换账号解不开：清空，重新输入


def load_settings():
    try:
        with open(settings_path(), encoding="utf-8") as f:
            d = json.load(f)
        if not isinstance(d, dict):
            return {}
    except (OSError, ValueError):
        return {}
    d["key"] = unprotect_key(d.get("key", ""))
    for r in d.get("recent", []) if isinstance(d.get("recent"), list) else []:
        if isinstance(r, dict):
            r["key"] = unprotect_key(r.get("key", ""))
    return d


def save_settings(d):
    d = dict(d)
    d["key"] = protect_key(d.get("key", ""))
    if isinstance(d.get("recent"), list):
        d["recent"] = [dict(r, key=protect_key(r.get("key", ""))) if isinstance(r, dict) else r
                       for r in d["recent"]]
    try:
        os.makedirs(base_dir(), exist_ok=True)
        with open(settings_path(), "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
    except OSError:
        pass


# ---------- 图形界面 ----------
MODES = {"two": "↔  双向同步：互相传播，冲突报出",
         "a2b": "→  本机 → 对方：本机是主",
         "b2a": "←  对方 → 本机：对方是主"}
MAX_RECENT = 10
MODE_SHORT = {"two": "双向", "a2b": "本机为主", "b2a": "对方为主"}
OLD_MODES = {"双向同步（新的覆盖旧的）": "two", "以本机为准（对方变得和本机一致）": "a2b",
             "以对方为准（本机变得和对方一致）": "b2a"}


def gui():
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    class XPBar(tk.Canvas):
        """Windows XP 风格进度条：白色凹槽 + 一格一格的绿色块。value 范围 0~1000。"""
        def __init__(self, parent):
            super().__init__(parent, height=18, highlightthickness=0, bd=0, bg="white")
            self.value = 0
            self.bind("<Configure>", lambda _: self._draw())

        def set(self, value):
            value = max(0, min(1000, value))
            if value != self.value:
                self.value = value
                self._draw()

        def _draw(self):
            self.delete("all")
            w, h = self.winfo_width(), self.winfo_height()
            if w < 10 or h < 8:
                return
            # 凹槽边框：外深灰、内浅灰，白底
            self.create_rectangle(0, 0, w - 1, h - 1, outline="#7a7a7a", fill="white")
            self.create_rectangle(1, 1, w - 2, h - 2, outline="#d4d0c8")
            filled = (w - 4) * self.value / 1000
            x = 2
            while x + 9 <= 2 + filled:  # 绿块 9px + 间隔 3px，XP 经典分段
                self.create_rectangle(x, 2, x + 9, h - 3, outline="", fill="#35b558")
                x += 12

    win = tk.Tk()
    win.title(f"LanSync 文件同步 v{VERSION}")
    try:
        win._icon_img = tk.PhotoImage(data=ICON_PNG_B64)
        win.iconphoto(True, win._icon_img)
    except tk.TclError:
        pass
    cfg = load_settings()
    global LANG
    LANG = cfg.get("lang") or LANG
    lang_v = tk.StringVar(value=LANG)
    folder = tk.StringVar(value=cfg.get("folder") or os.path.abspath("sync_folder"))
    key, target = tk.StringVar(value=cfg.get("key") or DEFAULT_KEY), tk.StringVar(value=cfg.get("target", ""))
    m0 = cfg.get("mode")
    mode_v = tk.StringVar(value=m0 if m0 in MODES else OLD_MODES.get(m0, "two"))
    delete = tk.BooleanVar(value=bool(cfg.get("delete", False)))
    auto, secs = tk.BooleanVar(), tk.StringVar(value=str(cfg.get("secs", "30")))
    workers_v = tk.StringVar(value=str(cfg.get("workers", "4")))
    ignore_v = tk.StringVar(value=cfg.get("ignore", "debug/, *.tmp"))
    only_v = tk.StringVar(value=cfg.get("only", ""))
    q, busy, stop_evt, meter = queue.Queue(), threading.Event(), threading.Event(), Meter()
    srv, spd = {"s": None, "applied": None}, [None]
    auto_target = [""]  # 上次自动填入的对方地址（搜索时只覆盖自动填的，不覆盖手填的）

    def log_ui(m):  # 只进窗口（同步过程中的日志由 sync() 自己写文件）
        q.put(time.strftime("[%H:%M:%S] ") + tr(m))

    def log(m):  # 窗口 + 日志文件
        log_ui(m)
        flog(m)

    def clear_view():
        txt.delete("1.0", "end")

    def open_logs():
        try:
            d = log_dir()
            if sys.platform == "win32":
                os.startfile(d)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", d])
            else:
                subprocess.Popen(["xdg-open", d])
        except Exception as e:
            log(f"无法打开日志文件夹：{e}")

    def nworkers():
        try:
            return max(1, min(8, int(workers_v.get())))
        except ValueError:
            return 4

    def snapshot():
        return dict(folder=folder.get(), key=key.get(), target=target.get(), mode=mode_v.get(),
                    delete=delete.get(), ignore=ignore_v.get(), only=only_v.get(), secs=secs.get(),
                    workers=workers_v.get(), lang=lang_v.get())

    recent = [r for r in cfg.get("recent", []) if isinstance(r, dict)][:MAX_RECENT]
    if not recent and cfg.get("target"):  # 旧版设置文件：把上次的配置作为第一条记录
        recent.append(dict(snapshot(), time="上次"))

    def save_all():
        d = snapshot()
        d["recent"] = recent
        save_settings(d)

    discovered, peer_cache, folder_cache = [], [], []

    def norm_target(t):
        """用于判断"是不是同一个对方"：本地文件夹用完整路径，设备用最后的 IP:端口"""
        t = str(t or "").strip()
        return t if os.path.isdir(t) else (t.split()[-1] if t else "")

    def refresh_peers():
        """对方下拉 = 历史记录（最新在前，最多 10 条）+ 局域网刚搜到的设备"""
        items, labels, seen = [], [], set()
        for r in recent:
            base = os.path.basename(str(r.get("folder", "")).rstrip("/\\")) or str(r.get("folder", ""))
            labels.append(f"{r.get('target', '')}   ({r.get('time', '')} · {MODE_SHORT.get(r.get('mode'), '双向')} · {base})")
            items.append(("recent", r))
            seen.add(norm_target(r.get("target")))
        for n, ip, pt in discovered:
            if f"{ip}:{pt}" not in seen:
                labels.append(f"{n}  {ip}:{pt}   (局域网发现)")
                items.append(("lan", f"{n}  {ip}:{pt}"))
        peer_cache[:] = items
        box.config(values=[tr(x) for x in labels])
        # 本机文件夹下拉 = 历史文件夹（每个文件夹只留最新一条，标注对应的对端）
        flabels, fitems, fseen = [], [], set()
        for r in recent:
            f = str(r.get("folder", ""))
            if not f or f in fseen:
                continue
            fseen.add(f)
            flabels.append(f"{f}   → {r.get('target', '')} ({r.get('time', '')} · {MODE_SHORT.get(r.get('mode'), '双向')})")
            fitems.append(r)
        folder_cache[:] = fitems
        ent_folder.config(values=[tr(x) for x in flabels])

    def remember(snap=None):
        r = dict(snap or snapshot(), time=time.strftime("%m-%d %H:%M"))
        ident = lambda x: (x.get("folder"), norm_target(x.get("target")), x.get("mode"))
        recent[:] = [x for x in recent if ident(x) != ident(r)]
        recent.insert(0, r)  # 最新的放最前，只保留最近 MAX_RECENT 条
        del recent[MAX_RECENT:]
        refresh_peers()
        save_all()

    def restore(r):
        """历史记录：恢复当时的整套配置（文件夹+对应对端+方向等）"""
        folder.set(r.get("folder", "")); key.set(r.get("key") or DEFAULT_KEY); target.set(r.get("target", ""))
        mode_v.set(r.get("mode") if r.get("mode") in MODES else "two")
        delete.set(bool(r.get("delete"))); ignore_v.set(r.get("ignore", "")); only_v.set(r.get("only", ""))
        workers_v.set(str(r.get("workers", "4"))); secs.set(str(r.get("secs", "30")))
        mode_changed()
        apply()
        log(f"已恢复历史配置：{r.get('folder', '')} → {r.get('target', '')}（{r.get('time', '')}）")

    def pick_peer(_=None):
        i = box.current()
        if not isinstance(i, int) or not 0 <= i < len(peer_cache):
            return
        kind, pl = peer_cache[i]
        if kind == "lan":  # 局域网发现的设备：只填地址
            target.set(pl)
            return
        restore(pl)

    def pick_folder(_=None):
        i = ent_folder.current()
        if isinstance(i, int) and 0 <= i < len(folder_cache):
            restore(folder_cache[i])

    def apply():
        """把当前文件夹/口令应用到本机服务；没变化时不重复刷日志"""
        if not key.get():
            key.set(DEFAULT_KEY)
            log(f"口令不能为空，已恢复默认口令 {DEFAULT_KEY}")
        save_all()
        os.makedirs(folder.get(), exist_ok=True)
        if srv["s"] is None:
            try:
                srv["s"] = start_server(folder.get(), key.get())
                start_responder()
            except OSError as e:
                return log(f"服务启动失败（端口被占用？）：{e}")
        if srv["applied"] == (folder.get(), key.get()):
            return
        srv["applied"] = (folder.get(), key.get())
        Handler.root, Handler.key = folder.get(), key.get()
        log(f"本机服务已就绪：{socket.gethostname()}:{HTTP_PORT}，目录 {folder.get()}")

    def browse_local():
        d = filedialog.askdirectory()
        if d:
            folder.set(d)
            apply()

    def browse_peer():
        d = filedialog.askdirectory()
        if d:
            target.set(d)

    def find(auto_start=False):
        def run():
            log("正在搜索局域网设备…")
            peers = discover()
            discovered[:] = peers
            win.after(0, refresh_peers)
            log(f"找到 {len(peers)} 台设备" + ("" if peers else "（对方需先打开本工具）"))
            # 只在对方栏为空、或还是上次自动填的值时才自动填，不覆盖手填的地址
            if peers and target.get().strip() in ("", auto_target[0]):
                val = f"{peers[0][0]}  {peers[0][1]}:{peers[0][2]}"
                auto_target[0] = val
                win.after(0, lambda: target.set(val))
        threading.Thread(target=run, daemon=True).start()

    def risky():
        return delete.get() and mode_v.get() != "two"

    def short(t, n=50):
        """按显示宽度截短（中文算 2 格），保证提示框每行都放得下"""
        t = str(t)
        w = lambda ch: 2 if ord(ch) > 0x2E7F else 1
        if sum(map(w, t)) <= n:
            return t
        head, tail, hw, tw = "", "", 0, 0
        for ch in t:
            if hw + w(ch) > n // 3:
                break
            head += ch; hw += w(ch)
        for ch in reversed(t):
            if tw + w(ch) > n - hw - 1:
                break
            tail = ch + tail; tw += w(ch)
        return head + "…" + tail

    def refresh_banner(*_):
        m = mode_v.get()
        me = f"本机  {short(folder.get())}"
        other = f"对方  {short(target.get().strip() or '（尚未选择）')}"
        if m == "two":
            txt_ = (f"两边地位相同：\n  {me}\n  {other}\n谁的文件新就用谁的，缺的互相补齐，不会删除任何文件。")
            banner.config(text=tr(txt_), bg="#e8f1ff", fg="#1a3d7c")
        else:
            master, slave = (me, other) if m == "a2b" else (other, me)
            tail = ("从机多余的文件会被删除（旧版本先放进备份）。" if delete.get() else "从机多余的文件保留不动。")
            banner.config(text=tr(f"主（以它为准）：{master}\n从（将被改动）：{slave}\n从机上的差异文件会被主机版本覆盖；\n{tail}"),
                          bg="#fff1de", fg="#8a4b00")

    def confirm_risky_auto():
        """自动同步开着时改成「单向+删除」也要确认，不能绕过开启时的确认"""
        return not (auto.get() and risky()) or messagebox.askyesno(tr("确认"), tr("自动同步会反复执行「删除从机多余文件」。\n确定吗？"))

    def mode_changed():
        chk.config(state="normal" if mode_v.get() != "two" else "disabled")
        if mode_v.get() == "two":
            delete.set(False)
        elif not confirm_risky_auto():
            delete.set(False)
        refresh_banner()

    def delete_changed():
        if delete.get() and not confirm_risky_auto():
            delete.set(False)
        refresh_banner()

    preview_items = []  # 预览列表当前内容：[{act, rel, size}]

    def go(dry=False, manual=True, pick=None):
        if busy.is_set():
            return
        apply()  # 手动改了文件夹/口令没点应用，同步前先应用，避免服务端还是旧的
        mode, dele = mode_v.get(), risky()
        if manual and dele and not dry and not messagebox.askyesno(tr("确认"), tr("将删除从机上多余的文件（会先放进 .lansync_backup 备份）。\n确定继续吗？")):
            return
        try:
            peer = open_peer(folder.get(), target.get(), key.get())  # 哈希+冲突检测默认常开
        except Exception as e:
            return log(f"✗ {e}")
        pats = parse_ignore(ignore_v.get()) + load_ignore_file(folder.get())
        snap = snapshot()
        stop_evt.clear()
        busy.set()

        plan_out = [] if dry else None

        def run():
            try:
                log(f"—— {MODES[mode]} ——")
                sync(DirBackend(folder.get()), peer, mode, dele, dry, log_ui, pats, meter,
                     nworkers(), stop_evt, parse_ignore(only_v.get()),
                     pick=pick, plan_out=plan_out)
                if dry:
                    win.after(0, lambda: show_preview(plan_out))
                if not dry:  # 同步真正跑通了才记进历史，失败/预览不污染记录
                    win.after(0, lambda: remember(snap))
            except Exception as e:
                log(f"✗ 无法同步：{e}")
                meter.end(f"✗ 无法同步：{e}")
            busy.clear()
        threading.Thread(target=run, daemon=True).start()

    def stop():
        if busy.is_set():
            stop_evt.set()
            log("正在停止…")

    def on_auto():
        if auto.get() and risky() and not messagebox.askyesno(tr("确认"), tr("自动同步会反复执行「删除从机多余文件」。\n确定开启吗？")):
            auto.set(False)

    def update_progress():
        s = meter.snap()
        if s["running"]:
            if spd[0] is None:
                spd[0] = Speed()
            v = spd[0].update(s["done"])
            frac = s["done"] / s["total"] if s["total"] else (s["fdone"] / s["files"] if s["files"] else 0)
            pb_all.set(min(frac, 1.0) * 1000)
            lbl_all.config(text=tr(progress_text(s, v)))
            act = s["active"]
            if act:
                rel, d, sz = max(act, key=lambda x: x[2])
                pb_cur.set((d / sz * 1000) if sz else 0)
                more = f"   （另有 {len(act) - 1} 个并行传输）" if len(act) > 1 else ""
                lbl_cur.config(text=tr(f"当前：{rel}   {hsize(d)} / {hsize(sz)}{more}"))
        else:
            spd[0] = None
            if s["summary"]:
                lbl_all.config(text=tr(s["summary"]))
                lbl_cur.config(text="")
                pb_cur.set(0)
                if s["total"] and not stop_evt.is_set():
                    pb_all.set(1000)

    def tick():
        lines = []
        while True:
            try:
                lines.append(q.get_nowait())
            except queue.Empty:
                break
        got = bool(lines)
        if len(lines) > 600:  # 积压太多（如几万个文件）：只显示失败/冲突 + 最后 400 行，其余见日志文件
            keep = [x for x in lines[:-400] if "✗" in x or "⚠" in x]
            skipped = len(lines) - 400 - len(keep)
            lines = keep + [f"…（此处省略 {skipped} 行，完整内容见日志文件）"] + lines[-400:]
        for x in lines:
            txt.insert("end", x + "\n", ("err",) if ("✗" in x or "⚠" in x) else ())
        if got:
            if int(txt.index("end-1c").split(".")[0]) > 5000:  # 只保留最近 5000 行
                txt.delete("1.0", "end-5000lines")
            txt.see("end")
        update_progress()
        btn_stop.config(state="normal" if busy.is_set() else "disabled")
        win.after(200, tick)

    def loop():
        if auto.get():
            go(manual=False)
        try:
            n = min(3600, max(10, int(secs.get())))  # 自动同步间隔 10~3600 秒
        except ValueError:
            n = 30
        win.after(n * 1000, loop)

    left = ttk.Frame(win)
    left.grid(row=0, column=0, sticky="nsew")
    win.columnconfigure(0, weight=618)  # 操作区 : 日志区 = 黄金比 61.8 : 38.2
    win.columnconfigure(1, weight=382)
    win.rowconfigure(0, weight=1)
    p = dict(padx=6, pady=4)
    r1 = ttk.Frame(left); r1.pack(fill="x", **p)
    ttk.Label(r1, text="本机文件夹").pack(side="left")
    ent_folder = ttk.Combobox(r1, textvariable=folder)  # 下拉选历史文件夹，自动带出对应对端
    ent_folder.pack(side="left", fill="x", expand=True, padx=6)
    ent_folder.bind("<<ComboboxSelected>>", pick_folder)
    ent_folder.bind("<FocusOut>", lambda _: apply())
    ent_folder.bind("<Return>", lambda _: apply())
    ttk.Button(r1, text="选择…", command=browse_local).pack(side="left")
    btn_lang = ttk.Button(r1, text="EN", width=4, command=lambda: toggle_lang())
    btn_lang.pack(side="left", padx=(6, 0))

    r2 = ttk.Frame(left); r2.pack(fill="x", **p)
    ttk.Label(r2, text="共享口令").pack(side="left")
    ent_key = ttk.Entry(r2, textvariable=key, show="*", width=16)
    ent_key.pack(side="left", padx=6)
    ent_key.bind("<FocusOut>", lambda _: apply())
    ent_key.bind("<Return>", lambda _: apply())
    ttk.Button(r2, text="应用", command=apply).pack(side="left")
    ttk.Label(r2, text="（两边需一致；传输不加密，请走私有网络/白名单）").pack(side="left", padx=6)
    r2b = ttk.Frame(left); r2b.pack(fill="x", **p)
    lbl_key_warn = tk.Label(r2b, text="", fg="#c0392b")
    lbl_key_warn.pack(side="left", padx=6)

    def refresh_key_warn(*_):
        lbl_key_warn.config(
            text=tr("⚠ 正在使用默认口令，建议改成自己的") if key.get() == DEFAULT_KEY else "")
    key.trace_add("write", refresh_key_warn)
    refresh_key_warn()

    r3 = ttk.Frame(left); r3.pack(fill="x", **p)
    ttk.Label(r3, text="对方").pack(side="left")
    box = ttk.Combobox(r3, textvariable=target)
    box.pack(side="left", fill="x", expand=True, padx=6)
    box.bind("<<ComboboxSelected>>", pick_peer)
    ttk.Button(r3, text="搜索设备", command=find).pack(side="left")
    ttk.Button(r3, text="选本地文件夹…", command=browse_peer).pack(side="left", padx=(6, 0))
    hint = ttk.Frame(left); hint.pack(fill="x", padx=8)
    ttk.Label(hint, text="下拉里有历史记录（选中恢复当时整套配置）和局域网设备；也可直接填互联网 IP:端口，或选本地文件夹",
              foreground="gray").pack(side="left")

    lf = ttk.LabelFrame(left, text="同步方向（谁是主）")
    lf.pack(fill="x", **p)
    lf.columnconfigure(0, weight=1)
    for i, (code, text) in enumerate(MODES.items()):
        ttk.Radiobutton(lf, text=text, value=code, variable=mode_v,
                        command=mode_changed).grid(row=i, column=0, sticky="w", padx=8, pady=1)
    chk = ttk.Checkbutton(lf, text="单向时删除从机多余文件（先备份）", variable=delete,
                          command=delete_changed, state="disabled")
    chk.grid(row=3, column=0, sticky="w", padx=8, pady=(2, 4))
    # 操作按钮放在方向框右侧空白处，省一行高度
    r5 = ttk.Frame(lf)
    r5.grid(row=0, column=1, rowspan=4, sticky="ne", padx=(4, 8), pady=4)
    r5a = ttk.Frame(r5); r5a.pack(anchor="e")
    ttk.Button(r5a, text="预览（不执行）", command=lambda: go(dry=True)).pack(side="left")
    ttk.Button(r5a, text="立即同步", command=go).pack(side="left", padx=6)
    btn_stop = ttk.Button(r5a, text="停止", command=stop, state="disabled")
    btn_stop.pack(side="left")
    r5b = ttk.Frame(r5); r5b.pack(anchor="e", pady=(8, 0))
    ttk.Checkbutton(r5b, text="自动同步，每", variable=auto, command=on_auto).pack(side="left")
    ttk.Entry(r5b, textvariable=secs, width=5).pack(side="left")
    ttk.Label(r5b, text="秒").pack(side="left")
    ttk.Label(r5b, text="  并发").pack(side="left")
    ttk.Spinbox(r5b, from_=1, to=8, width=3, textvariable=workers_v).pack(side="left")
    banner = tk.Label(left, justify="left", anchor="w", height=4, padx=10, pady=6, relief="groove")
    banner.pack(fill="x", **p)
    for v in (folder, target, mode_v, delete):
        v.trace_add("write", refresh_banner)

    r4b = ttk.Frame(left); r4b.pack(fill="x", **p)
    ttk.Label(r4b, text="忽略规则").pack(side="left")
    ttk.Entry(r4b, textvariable=ignore_v).pack(side="left", fill="x", expand=True, padx=6)
    ttk.Label(r4b, text="逗号分隔，目录加 /").pack(side="left")
    r4c = ttk.Frame(left); r4c.pack(fill="x", **p)
    ttk.Label(r4c, text="仅同步").pack(side="left")
    ttk.Entry(r4c, textvariable=only_v).pack(side="left", fill="x", expand=True, padx=6)
    ttk.Label(r4c, text="空=全部，如 *.sh").pack(side="left")

    pf = ttk.LabelFrame(left, text="传输进度"); pf.pack(fill="x", **p)
    pb_all = XPBar(pf); pb_all.pack(fill="x", padx=8, pady=(6, 0))
    lbl_all = ttk.Label(pf, text="空闲，等待同步"); lbl_all.pack(anchor="w", padx=8)
    pb_cur = XPBar(pf); pb_cur.pack(fill="x", padx=8, pady=(4, 0))
    lbl_cur = ttk.Label(pf, text=""); lbl_cur.pack(anchor="w", padx=8, pady=(0, 4))

    lg = ttk.LabelFrame(win, text="日志 / 预览列表")
    lg.grid(row=0, column=1, sticky="nsew", padx=(0, 8), pady=6)
    bar = ttk.Frame(lg); bar.pack(side="top", fill="x", padx=4, pady=2)
    ttk.Button(bar, text="清空显示", command=clear_view).pack(side="left")
    ttk.Button(bar, text="打开日志文件夹", command=open_logs).pack(side="left", padx=6)
    ttk.Label(bar, text="完整日志自动保存到文件", foreground="gray").pack(side="left")
    nb = ttk.Notebook(lg)
    nb.pack(fill="both", expand=True)
    tab_log = ttk.Frame(nb); nb.add(tab_log, text="日志")
    sb = ttk.Scrollbar(tab_log, orient="vertical")
    sb.pack(side="right", fill="y")
    txt = tk.Text(tab_log, width=34, wrap="word", yscrollcommand=sb.set)
    txt.tag_config("err", foreground="#c0392b")
    txt.pack(side="left", fill="both", expand=True)
    sb.config(command=txt.yview)
    tab_prev = ttk.Frame(nb); nb.add(tab_prev, text="预览列表")
    pbar = ttk.Frame(tab_prev); pbar.pack(side="top", fill="x", padx=4, pady=2)
    ttk.Button(pbar, text="同步选中", command=lambda: sync_picked()).pack(side="left")
    ttk.Button(pbar, text="全选", command=lambda: tree.selection_set(tree.get_children())).pack(side="left", padx=6)
    ttk.Label(pbar, text="双击单个同步，Ctrl/Shift 多选，右键菜单", foreground="gray").pack(side="left")
    tsb = ttk.Scrollbar(tab_prev, orient="vertical")
    tsb.pack(side="right", fill="y")
    ttk.Style().configure("Preview.Treeview", rowheight=30)  # 预览列表行距调大，好点选
    tree = ttk.Treeview(tab_prev, columns=("act", "rel", "size"), show="headings", style="Preview.Treeview",
                        selectmode="extended", yscrollcommand=tsb.set)
    tree.heading("act", text="动作"); tree.heading("rel", text="文件"); tree.heading("size", text="大小")
    tree.column("act", width=36, stretch=False, anchor="center")
    tree.column("rel", width=220)
    tree.column("size", width=70, stretch=False, anchor="e")
    tree.pack(side="left", fill="both", expand=True)
    tsb.config(command=tree.yview)
    ACT_TEXT = {"up": "↑", "down": "↓"}  # 动作列只标上下箭头，其余留空

    def show_preview(items):
        preview_items.clear()
        preview_items.extend(items)
        tree.delete(*tree.get_children())
        for i, it in enumerate(items):
            tree.insert("", "end", iid=str(i),
                        values=(ACT_TEXT.get(it["act"], ""), it["rel"],
                                hsize(it["size"]) if it["size"] else ""))
        nb.select(tab_prev)
        log(f"预览列表共 {len(items)} 项：双击单个同步，或多选后点「同步选中」")

    def picked_rels():
        return [preview_items[int(i)]["rel"] for i in tree.selection()
                if preview_items[int(i)]["act"] != "conflict"]

    def sync_picked():
        rels = picked_rels()
        if not rels:
            return log("预览列表里先选文件（冲突项不能直接同步，需手动处理）")
        log(f"同步选中 {len(rels)} 项")
        go(pick=set(rels))

    def sync_one(event=None):
        sel = tree.selection()
        if not sel:
            return
        it = preview_items[int(sel[0])]
        if it["act"] == "conflict":
            return log(f"⚠ {it['rel']} 是冲突：保留想要的一边，删掉/改名另一边再同步")
        log(f"单独同步：{it['rel']}")
        go(pick={it["rel"]})

    tree.bind("<Double-1>", sync_one)
    menu = tk.Menu(tree, tearoff=0)
    menu.add_command(label=tr("同步选中"), command=sync_picked)
    menu.add_command(label=tr("同步全部"), command=lambda: go())
    menu.add_separator()
    menu.add_command(label=tr("全选"), command=lambda: tree.selection_set(tree.get_children()))
    menu.add_command(label=tr("重新预览"), command=lambda: go(dry=True))

    def popup_menu(event):
        row = tree.identify_row(event.y)
        if row and row not in tree.selection():
            tree.selection_set(row)
        menu.tk_popup(event.x_root, event.y_root)
    tree.bind("<Button-3>", popup_menu)

    # 窗口高度按左侧内容自动计算：不留空白，也不会因字体/缩放不同而被裁掉
    win.update_idletasks()
    wh = left.winfo_reqheight() + 4
    win.geometry(f"1120x{wh}")  # 英文标签更长，默认宽一点
    win.minsize(1020, wh)

    split_w = [0]

    def golden_split(event=None):
        """分割线保持在黄金分割位：操作区占 61.8%，日志区占 38.2%，拉伸窗口时比例不变"""
        if event is not None and event.widget is not win:
            return
        w = win.winfo_width()
        if w <= 1 or abs(w - split_w[0]) < 2:
            return
        split_w[0] = w
        left_w = round(w * 0.618)
        win.columnconfigure(0, minsize=left_w)
        win.columnconfigure(1, minsize=max(200, w - left_w - 8))

    win.bind("<Configure>", golden_split)
    win.after(0, golden_split)

    def on_close():
        save_all()
        stop_evt.set()
        win.destroy()

    win.protocol("WM_DELETE_WINDOW", on_close)
    log(f"LanSync v{VERSION}，日志目录：{log_dir()}")
    log("提示：传输不加密，请在局域网/私有网络/白名单环境中使用，勿直接暴露公网")
    def apply_lang():
        """按当前 LANG 翻译所有静态控件文字（中英互换，靠 TR 正反查）"""
        def walk(w):
            try:
                t = w.cget("text")
            except Exception:
                t = ""
            if t:
                if LANG == "en" and t in TR:
                    w.config(text=TR[t])
                elif LANG == "zh" and t in _TR_REV:
                    w.config(text=_TR_REV[t])
            for c in w.winfo_children():
                walk(c)
        walk(win)
        for tab, zh in ((tab_log, "日志"), (tab_prev, "预览列表")):
            nb.tab(tab, text=tr(zh) if LANG == "en" else zh)
        for col, zh in (("act", "动作"), ("rel", "文件"), ("size", "大小")):
            tree.heading(col, text=tr(zh) if LANG == "en" else zh)
        win.title(f"LanSync {tr('文件同步')} v{VERSION}")
        btn_lang.config(text="中文" if LANG == "en" else "EN")
        for idx, zh in ((0, "同步选中"), (1, "同步全部"), (3, "全选"), (4, "重新预览")):
            menu.entryconfig(idx, label=tr(zh) if LANG == "en" else zh)
        refresh_banner(); refresh_peers()

    def toggle_lang():
        global LANG
        LANG = "en" if LANG == "zh" else "zh"
        lang_v.set(LANG)
        apply_lang()
        save_all()

    if LANG == "en":
        apply_lang()
    refresh_peers(); mode_changed(); apply(); tick(); win.after(5000, loop); find(True)
    win.mainloop()


# ---------- 命令行 ----------
def cli_progress(meter, done):
    spd, tty = Speed(), sys.stdout and sys.stdout.isatty()
    while not done.wait(1):
        s = meter.snap()
        if tty and s["running"]:
            line = progress_text(s, spd.update(s["done"]))
            print("\r" + line[:78].ljust(78), end="", flush=True)


def speed_test(peer, key=DEFAULT_KEY, conns=16, mb=512, up=False):
    """内置测速：多连接拉/推内存数据（不读盘不写盘），测纯网络+收发吞吐"""
    host, _, port = peer.partition(":")
    port = int(port or HTTP_PORT)
    per = (mb << 20) // conns
    got = [0] * conns
    errs = []

    def one_up(i):
        try:
            path = "/speedup"
            zh = hashlib.sha256()
            for _ in range(per // NET_BLOCK):
                zh.update(bytes(NET_BLOCK))
            zh.update(bytes(per % NET_BLOCK))
            sh = _sign(key, "PUT", path, zh.hexdigest())
            sock = socket.create_connection((host, port), timeout=30)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.sendall((f"PUT {path} HTTP/1.1\r\nHost: {host}:{port}\r\n"
                          f"Content-Length: {per}\r\nX-Ts: {sh['X-Ts']}\r\nX-Nonce: {sh['X-Nonce']}\r\n"
                          f"X-Body: {sh['X-Body']}\r\nX-Sig: {sh['X-Sig']}\r\n"
                          f"Connection: close\r\n\r\n").encode())
            block = bytes(NET_BLOCK)
            left = per
            while left > 0:
                b = block if left >= len(block) else block[:left]
                sock.sendall(b)
                left -= len(b)
            sock.recv(65536)
            got[i] = per
            sock.close()
        except Exception as e:
            errs.append(e)

    def one(i):
        try:
            path = f"/speed?n={per}"
            sh = _sign(key, "GET", path, _body_tag(None, None))
            sock = socket.create_connection((host, port), timeout=30)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.sendall((f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\n"
                          f"X-Ts: {sh['X-Ts']}\r\nX-Nonce: {sh['X-Nonce']}\r\n"
                          f"X-Body: {sh['X-Body']}\r\nX-Sig: {sh['X-Sig']}\r\nConnection: close\r\n\r\n").encode())
            buf = b""
            while b"\r\n\r\n" not in buf:
                buf += sock.recv(65536)
            head, rest = buf.split(b"\r\n\r\n", 1)
            if b" 200 " not in head.split(b"\r\n")[0]:
                raise IOError(head.split(b"\r\n")[0].decode("iso-8859-1"))
            n = len(rest)
            view = memoryview(bytearray(LOCAL_BLOCK))
            while n < per:
                k = sock.recv_into(view)
                if not k:
                    break
                n += k
            got[i] = n
            sock.close()
        except Exception as e:
            errs.append(e)

    print(tr(f"测速{'（上传）' if up else ''}：{host}:{port}，{conns} 连接，每连接 {per >> 20} MB（内存数据，不读盘不写盘）"), flush=True)
    t0 = time.time()
    threads = [threading.Thread(target=one_up if up else one, args=(i,)) for i in range(conns)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    dt = time.time() - t0
    total = sum(got)
    if errs:
        print(tr(f"出错：{errs[0]}"), flush=True)
    print(tr(f"共 {hsize(total)}，用时 {dt:.1f} 秒，平均 {total / dt / 1048576:.1f} MB/s"), flush=True)
    if errs:
        return None  # 失败：main 据此退出码非 0，菜单脚本“测试连接”能判断
    return total / dt / 1048576


def main():
    ap = argparse.ArgumentParser(description=tr(f"轻量文件同步 v{VERSION}"))
    ap.add_argument("--version", action="version", version=f"LanSync {VERSION}")
    sub = ap.add_subparsers(dest="cmd")
    s1 = sub.add_parser("serve", help=tr("仅作为被同步端运行"))
    s1.add_argument("folder"); s1.add_argument("--key", default=DEFAULT_KEY, help=tr("口令，默认 666666")); s1.add_argument("--port", type=int, default=HTTP_PORT)
    s1.add_argument("--mode", choices=["two", "push", "pull"], default="two",
                    help=tr("two 双向 / push 本机是主（对方只能拉）/ pull 对方是主（对方只能写）"))
    s1.add_argument("--only", default="", help=tr('仅同步匹配的文件，逗号分隔，如 "*.sh"'))
    s2 = sub.add_parser("sync", help=tr("同步到对方（IP 或本地文件夹）"))
    s2.add_argument("folder"); s2.add_argument("peer", help=tr("IP[:端口] 或 本地文件夹路径"))
    s2.add_argument("--mode", choices=["two", "push", "pull"], default="two",
                    help=tr("two 双向 / push 本机是主 / pull 对方是主"))
    s2.add_argument("--delete", action="store_true", help=tr("单向模式下删除从机多余文件"))
    s2.add_argument("--no-hash", dest="hash", action="store_false",
                    help=tr("关闭哈希校验与冲突检测，只比大小+修改时间（大文件库首次扫描更快）"))
    s2.add_argument("--dry", action="store_true", help=tr("只预览，不执行"))
    s2.add_argument("--ignore", default="", help=tr('忽略规则，逗号分隔，如 "debug/,*.tmp"'))
    s2.add_argument("--only", default="", help=tr('仅同步匹配的文件，逗号分隔，如 "*.sh"'))
    s2.add_argument("--workers", type=int, default=4, help=tr("并发连接数 1-8"))
    s2.add_argument("--key", default=DEFAULT_KEY, help=tr("口令，默认 666666")); s2.add_argument("--every", type=int, default=0, help=tr("每 N 秒重复"))
    s3 = sub.add_parser("speed", help=tr("测速：多连接拉对方内存数据，测纯网络吞吐"))
    s3.add_argument("peer", help=tr("IP[:端口]"))
    s3.add_argument("--key", default=DEFAULT_KEY, help=tr("口令，默认 666666"))
    s3.add_argument("--conns", type=int, default=16, help=tr("连接数，默认 16"))
    s3.add_argument("--mb", type=int, default=512, help=tr("总数据量 MB，默认 512"))
    s3.add_argument("--up", action="store_true", help=tr("测上传（默认测下载）"))
    a = ap.parse_args()

    # 与 lsync 菜单脚本同一套口令规则：乱码/中文/空格口令直接拒绝，不存不用
    if a.cmd in ("serve", "sync", "speed") and not valid_key(a.key):
        print(tr("✗ 口令不合法：只支持英文、数字和 - _ . 三个符号，"
              "出现乱码/中文/空格请修正后重新输入。"), file=sys.stderr, flush=True)
        sys.exit(2)

    if a.cmd == "speed":
        if speed_test(a.peer, a.key, max(1, a.conns), max(1, a.mb), a.up) is None:
            sys.exit(1)
    elif a.cmd == "serve":
        os.makedirs(a.folder, exist_ok=True)
        try:
            start_server(a.folder, a.key, a.port, a.mode, parse_ignore(a.only))
        except OSError as e:
            print(tr(f"✗ 服务启动失败：端口 {a.port} 打不开（{e}）。"
                  f"常见原因：已经有一个 LanSync 服务在运行，或端口被占用/无权限。"),
                  file=sys.stderr, flush=True)
            sys.exit(1)
        start_responder(a.port)
        mode_text = {"two": "双向", "push": "本机是主，对方只能拉", "pull": "对方是主，对方只能写"}[a.mode]
        print(tr(f"服务运行中（{mode_text}），端口 {a.port}，目录 {os.path.abspath(a.folder)}"
              + (f"，仅同步 {a.only}" if a.only else "") + "（Ctrl+C 退出）"), flush=True)
        while True:
            time.sleep(3600)
    elif a.cmd == "sync":
        os.makedirs(a.folder, exist_ok=True)
        mode = {"two": "two", "push": "a2b", "pull": "b2a"}[a.mode]
        if a.delete and mode == "two":
            print(tr("提示：双向模式不同步删除，--delete 不生效（单向 push/pull 才生效）"))

        tty = bool(sys.stdout and sys.stdout.isatty())

        def clog(m):
            print(("\r" + " " * 78 + "\r" if tty else "") + m, flush=True)
        ok = True
        while True:
            meter, done = Meter(), threading.Event()
            threading.Thread(target=cli_progress, args=(meter, done), daemon=True).start()
            try:
                ok = sync(DirBackend(a.folder, a.hash), open_peer(a.folder, a.peer, a.key, a.hash), mode,
                          a.delete, a.dry, clog,
                          parse_ignore(a.ignore) + load_ignore_file(a.folder), meter, max(1, min(8, a.workers)),
                          only=parse_ignore(a.only))
            except Exception as e:
                ok = False
                clog(f"✗ 无法同步：{e}")
                flog(f"✗ 无法同步：{e}")
            done.set()
            if not a.every:
                break
            time.sleep(a.every)
        sys.exit(0 if ok else 1)  # 有失败/冲突时退出码非 0，方便脚本判断
    else:
        gui()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
