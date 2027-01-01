"""工具執行權限：依「類別」決定自動執行、先問、或禁止。

模式（每個對話各自選，輸入框下方的權限鈕；新對話的預設值是設定裡的 default_mode，沒設定時為 ask）：
  auto      全自動：全部直接執行，危險指令也不問
  auto_ask  自動：全部直接執行，危險指令先問
  edits     改檔自動：讀、寫檔直接做；跑指令、連網、子代理、MCP 先問
  ask       先問我：讀檔與搜尋直接做，其餘先問
  readonly  唯讀：只能讀與搜尋，寫檔、跑指令一律擋下
  custom    自訂：照設定頁「權限」的表

另外兩層，所有模式都適用：
  - 危險指令（rm -rf、git push --force、format…）在全自動以外會自動執行的地方改成先問；排程等沒人能回答的對話直接擋下
  - 絕對禁止（刪整顆磁碟、家目錄、系統資料夾，格式化，fork bomb…）任何模式都擋，按「允許」也沒用；
    刪除看目標路徑（含 Git Bash 的 /c、cd 後的 *、變數、可解開的編碼指令、要執行的本機腳本內容）
  - 指令白名單（例如 git status、ls）在「先問」時直接放行；黑名單一律擋
"""
from __future__ import annotations

import re

CATS = {
    "read": ("讀取", "讀檔、搜尋檔案、看圖、網頁截圖、讀 Skill"),
    "write": ("寫入檔案", "建立、修改檔案，寫 Skill"),
    "exec": ("執行指令", "terminal、背景程序、桌面操作"),
    "network": ("網路", "網頁搜尋、讀網頁、生成圖片影片"),
    "agent": ("子代理與排程", "派子代理、建立排程"),
    "mcp": ("MCP 工具", "外部 MCP 伺服器提供的工具"),
    "other": ("其他", "沒有歸類的工具"),
}
DECISIONS = ("auto", "ask", "deny")

MODES = {
    "auto": ("全自動", "全部直接執行，危險指令也不問"),
    "auto_ask": ("自動", "全部直接執行；危險指令先問"),
    "edits": ("改檔自動", "讀、寫檔直接做；跑指令、連網先問"),
    "ask": ("先問我", "讀檔、搜尋直接做，其餘先問"),
    "readonly": ("唯讀", "只能讀和搜尋，寫檔、跑指令擋下"),
    "custom": ("自訂", "照設定頁「權限」的表"),
}
_A, _Q, _D = "auto", "ask", "deny"
TABLE = {
    "auto": dict(read=_A, write=_A, exec=_A, network=_A, agent=_A, mcp=_A, other=_A),
    "auto_ask": dict(read=_A, write=_A, exec=_A, network=_A, agent=_A, mcp=_A, other=_A),
    "edits": dict(read=_A, write=_A, exec=_Q, network=_Q, agent=_Q, mcp=_Q, other=_Q),
    "ask": dict(read=_A, write=_Q, exec=_Q, network=_A, agent=_Q, mcp=_Q, other=_Q),
    "readonly": dict(read=_A, write=_D, exec=_D, network=_A, agent=_D, mcp=_D, other=_D),
}
DEFAULT_CUSTOM = dict(TABLE["ask"])

TOOL_CAT = {
    "read_file": "read", "search_files": "read", "list_tree": "read", "vision_analyze": "read", "view_page": "read", "watch_video": "network", "skill_view": "read", "skills_list": "read",
    "current_time": "read", "system_info": "read", "todo": "read", "ask_user": "read",
    "tool_search": "read", "tool_describe": "read", "tool_call": "read", "session_search": "read",
    "write_file": "write", "patch": "write", "skill_write": "write", "Write": "write", "Edit": "write",
    "computer_use": "exec", "terminal": "exec", "process": "exec", "Bash": "exec",
    "web_search": "network", "web_extract": "network", "image_generate": "network", "image_generate_gpt": "network", "video_generate": "network",
    "memory": "write", "memory_view": "read", "memory_write": "write",
    "delegate_task": "agent", "schedule": "agent",
}

# 危險指令：全自動以外，會自動執行的時候改成先問
DANGER = [
    # git rm 只是從版本庫移除（檔案救得回來），不算；rm -f 刪單一檔案也不算
    (r"(?<!\bgit )\brm(?:\.exe)?\s+(?:-{1,2}[\w-]+\s+)*(?:-[a-zA-Z]*[rR][a-zA-Z]*|--recursive)\b", "rm -rf 遞迴刪除"),
    (r"\b(del|erase)\b(?=.*(?:\s/s\b|\*))", "del /s 大量刪除"),   # /q 只是不問確認，刪單一檔案常用，不算
    (r"\b(rd|rmdir)\s+.*?/s", "rmdir /s 刪除資料夾"),
    (r"Remove-Item\b.*-Recurse", "Remove-Item -Recurse 遞迴刪除"),
    (r"\bgit\s+push\b.*(--force|-f\b)", "git push --force 強制推送"),
    (r"\bgit\s+reset\s+--hard", "git reset --hard 丟掉改動"),
    (r"\bgit\s+clean\s+-[a-zA-Z]*f", "git clean -f 刪除未追蹤檔"),
    (r"\bgit\s+checkout\s+--\s+\.", "git checkout -- . 丟掉改動"),
    (r"\b(shutdown|reboot|halt|poweroff)\b", "關機或重開機"),
    (r"\breg\s+delete\b", "刪除登錄檔"),
    (r"\btaskkill\b.*\s/im\s", "依名稱結束程序"),
    (r"\b(pkill|killall)\b", "依名稱結束程序"),
    (r"\bchmod\s+-R\s+777", "chmod -R 777"),
    (r"\b(drop|truncate)\s+(table|database)\b", "刪除資料表"),
    (r"(curl|wget|iwr|Invoke-WebRequest)\b[^|]*\|\s*(ba|z)?sh\b", "下載後直接執行"),
    (r"\b(npm|pip|uv\s+pip)\s+(un)?install\s+(-g|--global)\b", "全域安裝套件"),
    (r">\s*/dev/sd[a-z]", "直接寫入磁碟"),
]
# 絕對禁止：任何模式都擋（全自動、「這個對話都允許」也一樣）。
# 磁碟層級的動作看指令本身；刪除看「刪什麼」：目標是磁碟根目錄、家目錄、系統資料夾才擋，專案裡的 rm -rf build 照常。
HARDLINE = [
    (r":\(\)\s*\{\s*:\|:&\s*\};:", "fork bomb"),
    (r"\bmkfs(\.\w+)?\b", "格式化磁碟"),
    (r"\bformat(?:\.com)?\s+[a-z]:(?=$|[\s/\\'\"])", "格式化磁碟"),
    (r"\b(format-volume|clear-disk|initialize-disk|remove-partition|reset-physicaldisk)\b", "格式化／清除磁碟"),
    (r"\bdiskpart\b.*(\s/s\s|\bclean\b|\bformat\b|\bdelete\s+(partition|volume|disk)\b)|\b(clean|format\b.*fs=|delete\s+(partition|volume))\b.*\|\s*diskpart\b", "diskpart 清除磁碟"),
    (r"\bdd\b.*\bof=(/dev/(sd|nvme|hd|disk)|\\\\\.\\physicaldrive)", "直接覆寫磁碟"),
    (r"\bvssadmin\b.*\bdelete\b|\bwmic\b.*\bshadowcopy\b.*\bdelete\b|\bwbadmin\b.*\bdelete\b", "刪除系統還原點、備份"),
    (r"\bbcdedit\b.*/delete\b", "刪除開機設定"),
]
HARD_DEL = "刪除整顆磁碟、家目錄或系統資料夾"
# 會刪東西的寫法（bash、cmd、PowerShell、Python、Node）
# 短的指令名（rm、del、ri…）後面接 = , ) ( . [ : 是程式碼裡的變數或函式名（const ri=…、slice(ri,mi)），不是指令；rm.exe 照樣是指令
_NOT_CMD = r"(?!\s*=(?!=)|[,)(\[:]|\.(?!exe\b))"
_DEL_VERB = re.compile(
    r"(?<![\w.$-])(?:rm|srm|rd|rmdir|del|erase|ri)\b" + _NOT_CMD + r"|(?<![\w.$-])(?:shred|rimraf|sdelete)\b"
    + r"|\bremove-item\b" +
    r"|\bfind\b.*\s-delete\b|\bfind\b.*-exec\s+rm\b|\brobocopy\b.*\s/(?:mir|purge)\b"
    r"|\brmtree\b|\bos\.remove|\bos\.unlink|\bunlink\(|\.rmsync\b|\.rmdirsync\b|\bfs\.rm\b|\bremove_dir_all\b|\bdeletetree\b")
# shell 的刪除指令（不含 os.remove、rmtree 這類程式碼裡的）：不帶引號的 f: 只有跟在這些後面才是磁碟
_SHELL_DEL = re.compile(r"(?<![\w.$-])(?:rm|srm|rd|rmdir|del|erase|ri)\b" + _NOT_CMD
                        + r"|(?<![\w.$-])(?:shred|rimraf|sdelete)\b|\bremove-item\b|\bfind\b.*\s-delete\b|\brobocopy\b")
_CMD_VERB = re.compile(r"(?<![\w.-])(?:rd|rmdir|del|erase|robocopy|cmd)\b")   # cmd 語法：/s /q 是參數不是磁碟
_CWD_VERB = re.compile(r"(?:^|[\s({])(?:cd|pushd|chdir|set-location|push-location|sl)\s+(?:/d\s+)?([^\s)}]+)")
_HERE = {"*", ".", "./", "./*", "*.*", ".*", "./.*"}


def _norm_path(t: str) -> str:
    t = re.sub(r"^[rbfu]{1,2}(?=['\"])", "", t)   # Python 的 r'…'、b'…'
    t = t.strip("'\"`()[],;").replace("\\", "/")
    if t.startswith("//") and len(t) <= 3:   # Git Bash 傳給 cmd 的參數寫法（//c、//s）
        return ""
    m = re.match(r"^([a-z]):(/.*)?$", t)
    if m:
        t = "/" + m.group(1) + (m.group(2) or "")
    t = re.sub(r"/{2,}", "/", t)
    while len(t) > 1 and (t.endswith("/") or t.endswith("/.")):
        t = t[:-2] if t.endswith("/.") else t[:-1]
    return t


def _home() -> str:
    import os

    return _norm_path(os.path.expanduser("~").lower())


def _protected(t: str, home: str) -> bool:
    if not t:
        return False
    glob = t.endswith("/*") or t.endswith("/.*")
    base = (t.rsplit("/", 1)[0] or "/") if glob else t
    if base == "/" or re.fullmatch(r"/[a-z]", base):          # 根目錄、磁碟根目錄（/c、C:\\）
        return True
    if base in ("<home>", home) or (home and base in {f"{home}/{d}" for d in (
            "desktop", "documents", "downloads", "pictures", "videos", "music", "onedrive", "appdata", ".ssh")}):
        return True
    return bool(re.fullmatch(r"/[a-z]/(users(/[^/*]+)?|windows(/system32)?|program files( \(x86\))?|programdata)", base))


_OWN_HOME = re.compile(r"""(?<![\w$.:-])home=("[^"]*"|'[^']*'|[^\s;&|)]+)""")


def _own_home(text: str) -> bool:
    """bash 分大小寫：自己指定過 home=build/x 的小寫 $home 是一般變數，不是家目錄 $HOME。
    沒指定過、指定的值就是家目錄或看不出來、PowerShell（不分大小寫，$home 就是家目錄）都回 False"""
    vals = _OWN_HOME.findall(text)
    if not vals or re.search(r"(?i)\b(?:powershell|pwsh|remove-item)\b|\$env:", text):
        return False
    home = _home()
    for v in vals:
        if (re.search(r"\$\(|`", v) and "mktemp" not in v) or re.search(r"(?i)userprofile|homepath", v):
            return False
        x = _expand(v, home)
        if _protected(_norm_path(x), home) or re.search(r"(?:<home>|" + re.escape(home) + r")(?![\w/.-])", x):
            return False
    return True


def _expand(s: str, home: str, own: bool = False) -> str:
    """把常見的家目錄、系統磁碟寫法換成實際路徑，同一串指令裡 X=/c 這種簡單指定也代進去。
    own：小寫 $home 是這段自己的變數（_own_home）"""
    if own:
        s = re.sub(r"\$home\b|\$\{home\}", "${own_dir}", s)
        s = re.sub(r"(?<![\w$.:-])home=", "own_dir=", s)
    s = s.lower()
    for k in ("$env:userprofile", "%userprofile%", "${home}", "$home", "%homepath%", "path.home()", "expanduser('~')", 'expanduser("~")',
              "os.homedir()", "$env:home"):
        s = s.replace(k, home or "<home>")
    for k in ("%systemdrive%", "$env:systemdrive", "%homedrive%", "$env:homedrive"):
        s = s.replace(k, "c:")
    for k in ("%systemroot%", "%windir%", "$env:windir", "$env:systemroot"):
        s = s.replace(k, "c:/windows")
    s = re.sub(r"(?<![\w/~])~(?=$|[/\s'\"*;&|)])", home or "<home>", s)
    for name, val in re.findall(r"(?:^|[\s;&|(])(?:export\s+|set\s+|\$)?([a-z_]\w*)\s?=\s?(['\"]?[^\s;&|'\"]+['\"]?)", s):
        val = val.strip("'\"")
        if val.startswith(("/", "~")) or re.match(r"[a-z]:", val):
            s = re.sub(r"\$\{?" + re.escape(name) + r"\}?(?!\w)|%" + re.escape(name) + "%", lambda _m, v=val: v, s)
    return s


def _decoded(cmd: str) -> list[str]:
    """看得到的編碼內容先解開再檢查：powershell -EncodedCommand、echo … | base64 -d。"""
    import base64

    out = []
    for m in re.finditer(r"(?i)-e(?:nc(?:odedcommand)?|c)?\s+([A-Za-z0-9+/=]{16,})", cmd):
        try:
            out.append(base64.b64decode(m.group(1)).decode("utf-16-le"))
        except Exception:
            pass
    for m in re.finditer(r"([A-Za-z0-9+/=]{16,})['\"]?\s*\|\s*base64\s+(?:-d|--decode)", cmd):
        try:
            out.append(base64.b64decode(m.group(1)).decode("utf-8"))
        except Exception:
            pass
    return out


def _hard_delete(cmd: str, cwd: str = "", depth: int = 0, own: bool | None = None) -> bool:
    home = _home()
    s = _expand(cmd, home, _own_home(cmd) if own is None else own)
    here = _norm_path(_expand(cwd, home)) if cwd else ""
    for seg in _SEG.split(s):
        mcd = _CWD_VERB.search(seg)
        if mcd and not _DEL_VERB.search(seg):
            here = _norm_path(mcd.group(1))
            continue
        if not _DEL_VERB.search(seg):
            continue
        cmd_style = bool(_CMD_VERB.search(seg)) and not re.search(r"(?<![\w.-])rm\b", seg)
        shell = bool(_SHELL_DEL.search(seg.lower()))
        # $X/ 、${X}/*：變數是空的就變成刪根目錄（常見的大災難寫法）
        if re.search(r"\$\{?\w+\}?['\"]?/\*?(?=$|[\s'\"])", seg):
            return True
        toks = [x for x in re.split(r"[\s=,]+|(?<=\()", seg) if x]   # rmtree('C:/')、rmSync('C:/',{…}) 拆出 C:/
        for t in toks:
            if t.startswith("-") and not t.startswith("-/"):
                continue
            raw = t.strip("'\"`()[],;")
            if cmd_style and re.fullmatch(r"/[a-z]", raw):   # cmd 的 /s /q 是參數，不是磁碟
                continue
            if not shell and re.fullmatch(r"[a-zA-Z]:|[/\\*.]", t):   # 程式碼裡的 lambda f:、ROOT / sid、a * b，不是磁碟（寫成字串 'D:'、'/' 照樣算）
                continue
            if _protected(_norm_path(t), home):
                return True
            if raw in _HERE and here and _protected(here, home):
                return True
    if depth == 0:
        return any(_hard_delete(x, cwd, 1, False) for x in _decoded(cmd))
    return False


# Python：只看實際呼叫的刪除、執行指令；測試資料、說明文字裡的 "rm -rf /"、"format C:" 只是字串
_PY_DEL = {"rmtree", "rmdir", "removedirs", "remove", "unlink", "send2trash"}
_PY_RUN = {"system", "popen", "run", "call", "check_call", "check_output", "Popen", "getoutput", "getstatusoutput",
           "create_subprocess_shell", "create_subprocess_exec", "startfile"}
_PY_PATH = {"Path", "PurePath", "WindowsPath", "PosixPath", "str", "fspath", "expanduser", "abspath", "realpath", "normpath"}


def _py_hard(src: str, depth: int = 0) -> bool | None:
    """Python 原始碼裡實際呼叫的刪除（rmtree、os.remove…）或執行指令（os.system、subprocess…）碰到絕對禁止的目標就 True。
    參數看字面值、同一檔的簡單指定（p = "C:/"）、Path(…)、Path.home()、f 字串、指令清單；語法解析不了回 None"""
    import ast

    try:
        tree = ast.parse(src)
    except (SyntaxError, ValueError, RecursionError):
        return None
    names: dict[str, list] = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.Assign):
            for t in n.targets:
                if isinstance(t, ast.Name):
                    names.setdefault(t.id, []).append(n.value)
        elif isinstance(n, (ast.AnnAssign, ast.NamedExpr)) and isinstance(n.target, ast.Name) and n.value is not None:
            names.setdefault(n.target.id, []).append(n.value)

    def fname(c) -> str:
        f = c.func
        if isinstance(f, ast.Call) and getattr(f.func, "id", "") == "getattr" and len(f.args) >= 2:   # getattr(shutil, "rmtree")(…)
            return (vals(f.args[1]) or [""])[0]
        return f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")

    def vals(e, d: int = 0) -> list[str]:
        if e is None or d > 6:
            return []
        if isinstance(e, ast.Constant):
            return [e.value] if isinstance(e.value, str) else []
        if isinstance(e, ast.Name):
            return [v for x in names.get(e.id, [])[:4] for v in vals(x, d + 1)][:4]
        if isinstance(e, ast.Call):
            f = fname(e)
            if f == "home" and not e.args:
                return ["~"]
            if f in ("getenv", "get") and e.args and any(v.upper() in ("USERPROFILE", "HOME") for v in vals(e.args[0], d + 1)):
                return ["~"]
            if f in _PY_PATH and e.args:
                return vals(e.args[0], d + 1)
            if f in ("resolve", "absolute", "expanduser") and isinstance(e.func, ast.Attribute):
                return vals(e.func.value, d + 1)
            return []
        if isinstance(e, ast.Subscript) and any(v.upper() in ("USERPROFILE", "HOME") for v in vals(e.slice, d + 1)):
            return ["~"]
        if isinstance(e, ast.BinOp) and isinstance(e.op, (ast.Add, ast.Div)):
            sep = "/" if isinstance(e.op, ast.Div) else ""
            return [a + sep + b for a in vals(e.left, d + 1)[:2] for b in vals(e.right, d + 1)[:2]]
        if isinstance(e, ast.JoinedStr):
            parts = [vals(x.value if isinstance(x, ast.FormattedValue) else x, d + 1)[:1] for x in e.values]
            return ["".join(p[0] for p in parts)] if all(parts) else []
        if isinstance(e, (ast.List, ast.Tuple)):
            return [" ".join((vals(x, d + 1)[:1] or ["?"])[0] for x in e.elts)]
        return []

    home = _home()
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        f = fname(n)
        first = n.args[0] if n.args else next((k.value for k in n.keywords if k.arg in ("path", "args", "cmd", "command", "source")), None)
        if f in _PY_DEL:
            if first is None and isinstance(n.func, ast.Attribute):   # Path("C:/").rmdir()
                first = n.func.value
            if any(_protected(_norm_path(_expand(t, home)), home) for t in vals(first)):
                return True
        elif f in _PY_RUN:
            if any(_match(HARDLINE, c) or _hard_delete(c, "") for c in vals(first)):
                return True
        elif f in ("exec", "eval") and depth < 2:
            if any(_py_hard(c, depth + 1) for c in vals(first)):
                return True
    return False


# 帶引號的 here-document 會原樣寫入檔案或交給 Python。只辨識單獨一行的寫法，
# 讓外層指令、管線、會展開變數的內容繼續走原本的指令檢查。
_PY_OUT = r"""(?:>>?|>\|)[ \t]*(?:[\w./-]+\.pyw?|"[\w ./-]+\.pyw?"|'[\w ./-]+\.pyw?')"""
_PY_HEREDOC = re.compile(
    r"^[ \t]*(?:cat[ \t]+" + _PY_OUT + r"|(?P<reverse>cat)"
    r"""|(?i:"(?:[\w ./:-]*/)?python(?:[\d.]*|\.exe)"|(?:[\w./:-]*/)?python(?:[\d.]*|\.exe)|py)"""
    r"(?:[ \t]+-[IBuESs]+|[ \t]+-X[ \t]+utf8)*(?:[ \t]+-)?)"
    r"""[ \t]*<<[ \t]*(?P<quote>['"])(?P<end>[a-zA-Z_]\w*)(?P=quote)[ \t]*"""
    r"(?(reverse)" + _PY_OUT + r"[ \t]*)\r?\n", re.M)


def _python_inputs(cmd: str) -> tuple[str, bool]:
    """把完整的 Python 輸入交給語法樹判斷，回傳外層指令與判斷結果。"""
    if "<<" not in cmd:
        return cmd, False
    parts, start = [], 0
    while m := _PY_HEREDOC.search(cmd, start):
        end = re.compile(r'^' + re.escape(m["end"]) + r'\r?$', re.M).search(cmd, m.end())
        if not end:
            break
        hit = _py_hard(cmd[m.end():end.start()])
        if hit:
            return cmd, True
        # 無法解析就保留原文。結尾標記後的指令另行檢查。
        parts.append(cmd[start:m.end()] if hit is False else cmd[start:end.start()])
        start = end.start()
    return "".join(parts) + cmd[start:], False


# python -c "…"：程式碼照 Python 解析
_PY_C = re.compile(r"(?<![\w.-])(?:python[\d.]*w?|py)(?:\.exe)?\s+(?:-\S+\s+(?:[^-\s'\"]\S*\s+)?)*?-c\s*(\"(?:[^\"\\]|\\.)*\"|'[^']*')", re.I)


_SCRIPT_EXT = r"\.(?:py|sh|bash|bat|cmd|ps1|psm1|js|mjs|cjs|ts|mts|cts)"
_SCRIPT = re.compile(r'"([^"]+' + _SCRIPT_EXT + r')"|\'([^\']+' + _SCRIPT_EXT + r")'|([^\s'\"]+" + _SCRIPT_EXT + r")\b", re.I)
_CD_ARG = re.compile(r"(?:^|[\s({])(?:cd|pushd|chdir|set-location|push-location|sl)\s+(?:/d\s+)?(\"[^\"]+\"|'[^']+'|[^\s)}]+)", re.I)
# 指令分段：&&、||、;、換行、背景執行的 &（2>&1、&> 不算）
_SEG = re.compile(r"&&|\|\||;|\n|(?<![>&<])&(?![>&])")


def _abs_path(p: str, here: str) -> str:
    """指令裡寫的路徑換成實際位置：/c/…（bash）、~、相對路徑（照目前所在的資料夾）"""
    import os

    p = p.strip("'\"").replace("\\", "/")
    m = re.match(r"^/([a-zA-Z])(/|$)", p)
    if m:
        p = m.group(1) + ":/" + p[3:]
    if p.startswith("~"):
        p = os.path.expanduser("~") + p[1:]
    if not (re.match(r"[a-zA-Z]:", p) or p.startswith("/")):
        p = os.path.join(here or os.getcwd(), p)
    return os.path.normpath(p)


# 會執行腳本的程式（第一個字是這些，或第一個字就是腳本本身，才算在執行；ls、grep、cp、diff 只是提到檔名）
_RUNNER = re.compile(r"(?:python[\d.]*w?|py|node(?:js)?|deno|bun|tsx|ts-node|bash|sh|zsh|dash|pwsh|powershell|cmd|"
                     r"source|\.|&|call|start|uv|uvx|npx|wsl|env|sudo|nohup|time|timeout|exec|cscript|wscript)(?:\.exe)?", re.I)


def _runs_script(seg: str, start: int) -> bool:
    words = re.findall(r'"[^"]*"|\'[^\']*\'|\S+', seg[:start])
    words = [w for w in words if not re.match(r"^\w+=", w)]   # FOO=1 python x.py
    if not words:
        return True   # 腳本本身就是第一個字（./x.sh、x.bat）
    return bool(_RUNNER.fullmatch(re.split(r"[/\\]", words[0].strip("'\""))[-1]))


def _script_of(cmd: str, cwd: str) -> list[tuple[str, str]]:
    """指令執行的是本機腳本（.py .sh .bat .ps1 .js .ts…）時，把腳本內容也拿來檢查。
    跟著指令裡的 cd／pushd 走（cd 專案 && node scratch/x.mjs），不然會到別的資料夾找、找不到就漏掉"""
    import os

    out, seen = [], set()
    here = _abs_path(cwd, "") if cwd else os.getcwd()
    for seg in re.split(_SEG.pattern + r"|\|", cmd):
        mcd = _CD_ARG.search(seg)
        if mcd:
            here = _abs_path(mcd.group(1), here)
        for m in _SCRIPT.finditer(seg):
            if not _runs_script(seg, m.start()):
                continue
            p = _abs_path(next(g for g in m.groups() if g), here)
            if p in seen:
                continue
            seen.add(p)
            try:
                if os.path.getsize(p) <= 512_000:
                    out.append((p, open(p, encoding="utf-8", errors="replace").read()))
            except OSError:
                pass
    return out


_DEL_DANGER = {"rm -rf 遞迴刪除", "del /s 大量刪除", "rmdir /s 刪除資料夾", "Remove-Item -Recurse 遞迴刪除"}
_DEL_WORDS = {"rm", "rd", "rmdir", "del", "erase", "remove-item", "ri", "cmd", "//c", "/c", "sudo"}


def _clear_outside(base: str, root: str) -> bool:
    """工作資料夾外面、路徑寫清楚又夠深的資料夾（D:\\tools\\runtimes\\舊版本）："自動"模式也直接刪。
    磁碟往下至少 3 層；系統資料夾、別的使用者、AppData、家目錄底下點開頭的、家目錄往下不到 2 層、
    私人資料夾（含它的上層）、工作資料夾的上層照樣問"""
    import os

    p = base.replace("\\", "/").rstrip("/")
    parts = [x for x in p.split("/") if x]
    if len(parts) < 4 or not re.fullmatch(r"[a-z]:", parts[0]):   # 磁碟 + 至少 3 層
        return False
    if parts[1].startswith(("windows", "program files", "programdata", "$", "system volume information", "recovery", "boot", "efi",
                            "perflogs", "msocache", "config.msi", "onedrivetemp")):   # 系統資料夾（含 Windows.old、$Recycle.Bin…）
        return False
    home = os.path.normcase(os.path.realpath(os.path.expanduser("~"))).replace("\\", "/").rstrip("/")
    if p.startswith(home + "/"):
        rest = p[len(home) + 1:].split("/")
        if len(rest) < 2 or rest[0] == "appdata" or rest[0].startswith("."):
            return False
    elif parts[1] == "users":   # 別的使用者、Public
        return False
    if (root + os.sep).replace("\\", "/").startswith(p + "/"):   # 刪工作資料夾的上層
        return False
    for d in settings()["private_dirs"]:
        q = os.path.normcase(os.path.realpath(os.path.expanduser(str(d)))).replace("\\", "/").rstrip("/")
        if q and (p == q or p.startswith(q + "/") or q.startswith(p + "/")):
            return False
    return True


_SH_HEREDOC = re.compile(r"""^[ \t]*cat[ \t]*>[ \t]*(?P<path>[\w./-]+\.sh)[ \t]*<<[ \t]*(?P<q>['"])(?P<end>[a-zA-Z_]\w*)(?P=q)[ \t]*\r?\n""", re.M)
# 腳本裡換資料夾、改參數、定義函式時，$1 不一定是呼叫時給的值
_SH_REBIND = re.compile(r"\b(?:cd|pushd|popd|shift|function|eval|source)\b|\bset\s+--(?=\s)|[\w-]\s*\(\s*\)\s*(?:[{(]|\r?\n)")


def _fill_script_args(cmd: str) -> str:
    """同一串指令寫好 .sh 又馬上執行：把腳本裡的 $1、$2 換成呼叫時寫明的參數，才看得出要刪哪裡。
    參數不是單純的文字、腳本沒在這裡執行、或 $1 可能被改掉，就保留原文。"""
    m = _SH_HEREDOC.search(cmd)
    end = m and re.compile(r"^" + re.escape(m["end"]) + r"\r?$", re.M).search(cmd, m.end())
    if not end:
        return cmd
    body, rest, path = cmd[m.end():end.start()], cmd[end.end():], re.escape(m["path"])
    calls = re.findall(r"(?:^|&&|;)[ \t]*(?:bash|sh)[ \t]+" + path + r"((?:[ \t]+\w[\w.,-]*(?=[\s;&|]|$))*)(?=[ \t]*(?:\r?$|[;&|]|\d?>))", rest, re.M)
    if not calls or len(calls) != len(re.findall(path, rest)) or any(".." in c for c in calls) \
            or _CD_ARG.search(rest) or _SH_REBIND.search(body):
        return cmd
    filled = []
    for c in calls:
        args = c.split()
        filled.append(re.sub(r"\$(?:([1-9])|\{([1-9])\})", lambda x: args[int(x[1] or x[2]) - 1] if int(x[1] or x[2]) <= len(args) else x[0], body))
    return cmd[:m.end()] + "\n".join(filled) + cmd[end.start():]


def _inside_only(cmd: str, cwd: str) -> bool:
    """這串指令要刪的每個目標，都確定在工作資料夾裡面（不含整個工作資料夾本身），
    或是外面路徑寫清楚又夠深的資料夾（_clear_outside）才回 True；看不出來就 False。"""
    import glob as _glob
    import os

    if not cwd:
        return False
    # 變數、指令代換、上層、管線、括號、從檔案讀清單（xargs、<）：執行前不知道會變成什麼。
    # 只看刪除那段和換資料夾那段，其他段（echo exit=$?、grep … | head）不影響要刪的目標
    unsure = re.compile(r"[$%`|<(){}]|\.\.|\bxargs\b")

    def real(p):
        p = p.replace("\\", "/")
        if p.startswith("?"):
            return p
        m = re.match(r"^/([a-zA-Z])(/|$)", p)
        if m:
            p = m.group(1) + ":/" + p[3:]
        if p.startswith("~"):
            p = os.path.expanduser("~") + p[1:]
        if p.startswith("/"):   # /usr、/tmp：Git Bash 對到安裝資料夾、WSL 又是另一處，不知道實際在哪
            return "?" + p
        return os.path.normcase(os.path.realpath(p))

    root = real(cwd)
    if root.startswith("?"):
        return False
    here = root
    for seg in _SEG.split(_fill_script_args(cmd)):
        if not seg.strip():
            continue
        mcd = _CD_ARG.search(seg)
        if mcd:
            if unsure.search(re.sub(r"^[\s({]+|[\s)}]+$", "", seg)) or _DEL_VERB.search(seg.lower()):
                return False
            arg = [w for w in seg[mcd.end(1):].split() if w not in (")", "}")]
            if arg:
                return False
            p = mcd.group(1).strip("'\"")
            here = real(p if re.match(r"[a-zA-Z]:|[/\\\\]|~", p) else os.path.join(here, p))
            continue
        if not _DEL_VERB.search(seg.lower()):
            continue
        if unsure.search(seg):
            return False
        cmd_style = bool(_CMD_VERB.search(seg.lower())) and not re.search(r"(?<![\w.-])rm\b", seg.lower())
        # 輸出重導向（> /dev/null、2>&1、>>log）不是要刪的目標
        words = re.sub(r"\d*&>>?\s*\S+|\d*>>?&\d+|\d*>>?\s*(?![-&])\S+", " ", seg).split()
        targets = [w.strip("'\"") for w in words if w.lower() not in _DEL_WORDS and w.lower() not in ("rm.exe", "then", "do", "else")
                   and not w.startswith("-") and not (cmd_style and re.fullmatch(r"/[a-zA-Z]", w))]
        if not targets:
            return False
        for t in targets:
            if t.strip("/\\") in ("", "*", ".", ".*", "*.*") or re.fullmatch(r"\.?[/\\]\*?", t):   # 整個工作資料夾的內容
                return False
            full = t if re.match(r"[a-zA-Z]:|[/\\\\]|~", t) else os.path.join(here, t)
            parts = re.split(r"[/\\]", full.replace("\\", "/"))
            gi = next((i for i, x in enumerate(parts) if _glob.has_magic(x)), None)
            base = real("/".join(parts[:gi]) if gi is not None else full)
            if gi is not None and gi < len(parts) - 1:   # 萬用字元在路徑中間
                return False
            if gi is not None:   # 萬用字元只在工作資料夾裡面放行
                if base != root and not base.startswith(root + os.sep):
                    return False
                if base == root and parts[gi] in ("*", ".*", "*.*"):
                    return False
                continue
            if base.startswith(root + os.sep):   # 連結會解到實際位置；等於工作資料夾本身也不算
                continue
            if base == root or not _clear_outside(base, root):
                return False
    return True


def hard_block(cmd: str, cwd: str = "") -> str:
    """絕對禁止的原因；沒碰到回空字串。"""
    outer, hit = _python_inputs(cmd)
    if hit:
        return HARD_DEL
    scan = outer
    for m in _PY_C.finditer(outer):   # python -c 的程式碼照 Python 看；解析得了就不再當指令文字比對
        s = m.group(1)
        hit = _py_hard(re.sub(r'\\(["\\$`])', r"\1", s[1:-1]) if s[0] == '"' else s[1:-1])
        if hit:
            return HARD_DEL
        if hit is False:
            scan = scan.replace(s, '""', 1)
    why = _match(HARDLINE, scan)
    if why:
        return why
    if _hard_delete(scan, cwd):
        return HARD_DEL
    for path, body in _script_of(outer, cwd):
        hit = _py_hard(body) if path.lower().endswith((".py", ".pyw")) else None
        if hit is None:   # 其他腳本、解析不了的 Python：逐行看
            own = not path.lower().endswith((".ps1", ".psm1")) and _own_home(body)
            hit = bool(_match(HARDLINE, body)) or any(_hard_delete(line, "", own=own) for line in body.splitlines() if _DEL_VERB.search(line.lower()))
        if hit:
            return HARD_DEL + "（在執行的腳本裡）"
    return ""


# 私密檔案：任何模式都不能讀、複製、上傳（瀏覽器密碼與 Cookie、私鑰、錢包、Windows 憑證、金鑰檔）
_B = r"(?:^|[/\s'\"=(])"
_E = r"(?=$|[\s'\")\],;|&])"
SECRET_FILES = [
    (_B + r"(?:login data(?: for account)?|logins\.json|key[34]\.db|cookies\.sqlite)" + _E
     + r"|/user data/(?:[^/\s]+/)*(?:cookies|web data|local state)" + _E, "瀏覽器存的密碼、Cookie"),
    (_B + r"id_(?:rsa|dsa|ecdsa|ed25519)(?:_sk)?" + _E + r"|/\.ssh/(?!config\b|known_hosts|authorized_keys|environment\b)[^\s/'\"]+(?<!\.pub)" + _E
     + r"|\.ppk" + _E, "SSH 私鑰"),
    (r"wallet\.dat\b|/electrum/wallets/|/exodus/exodus\.wallet|nkbihfbeogaeaoehlefnkodbefgpgknn", "加密錢包"),
    (r"/microsoft/(?:credentials|protect|vault)(?:/|" + _E + r")|/system32/config/(?:sam|security|system)" + _E, "Windows 憑證、密碼庫"),
    (_B + r"keys\.toml" + _E + r"|\.git-credentials\b|/\.aws/credentials\b|" + _B + r"[._]netrc" + _E, "金鑰、帳密檔"),
]
# 只是「用」私鑰不是讀出來：ssh -i、ssh-add、改權限、看在不在
_SECRET_USE = {"ssh", "ssh-add", "ssh-keygen", "chmod", "icacls", "ls", "dir", "stat", "test", "test-path", "["}
_CONTENT_ARGS = {"content", "new_string", "old_string", "text", "prompt", "message", "query", "queries", "question", "description", "summary",
                 "task", "goal", "context", "note", "body"}


def _strings(v, skip=()) -> list[str]:
    if isinstance(v, str):
        return [v]
    if isinstance(v, dict):
        return [s for k, x in v.items() if k not in skip for s in _strings(x, skip)]
    if isinstance(v, (list, tuple)):
        return [s for x in v for s in _strings(x, skip)]
    return []


# 發行包比較的是 ZIP 目錄裡的檔名。只有直接用在檔名篩選的字串才是比對條件。
_PY_INPUT = re.compile(
    r'''\A[ \t]*(?:"(?:[^"$`\n]*/)?python(?:[\d.]*|\.exe)"|(?:[\w./:-]*/)?python(?:[\d.]*|\.exe)|py)'''
    r'''(?:[ \t]+-[BIsEu])*[ \t]+-[ \t]*<<[ \t]*'(?P<end>[a-zA-Z_]\w*)'[ \t]*\r?\n''', re.I)


def _zip_name_filters(cmd: str) -> str:
    import ast

    if '.namelist(' not in cmd or len(cmd) > 200000:
        return cmd
    start = _PY_INPUT.match(cmd)
    if not start:
        return cmd
    stop = re.compile(r'^' + re.escape(start['end']) + r'\r?$', re.M).search(cmd, start.end())
    if not stop:
        return cmd
    code = cmd[start.end():stop.start()]
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError):
        return cmd
    if not any(isinstance(n, ast.Import) and any(a.name == 're' and not a.asname for a in n.names) for n in tree.body):
        return cmd
    if any(isinstance(n, ast.Name) and n.id == 're' and isinstance(n.ctx, ast.Store) for n in ast.walk(tree)):
        return cmd
    rows = code.encode().split(b'\n')
    for gen in ast.walk(tree):
        if not (isinstance(gen, ast.comprehension) and isinstance(gen.target, ast.Name)
                and isinstance(gen.iter, ast.Call) and isinstance(gen.iter.func, ast.Attribute)
                and gen.iter.func.attr == 'namelist' and not gen.iter.args and not gen.iter.keywords):
            continue
        for cond in gen.ifs:
            if not (isinstance(cond, ast.Call) and isinstance(cond.func, ast.Attribute)
                    and isinstance(cond.func.value, ast.Name) and cond.func.value.id == 're'
                    and cond.func.attr in ('match', 'search', 'fullmatch') and len(cond.args) in (2, 3)):
                continue
            pat, value = cond.args[:2]
            if not (isinstance(value, ast.Name) and value.id == gen.target.id and isinstance(pat, ast.Constant)
                    and isinstance(pat.value, str) and pat.lineno == pat.end_lineno):
                continue
            i = pat.lineno - 1
            rows[i] = rows[i][:pat.col_offset] + b' ' * (pat.end_col_offset - pat.col_offset) + rows[i][pat.end_col_offset:]
    return cmd[:start.end()] + b'\n'.join(rows).decode() + cmd[stop.start():]


def secret_file(name: str, args: dict, cwd: str = "") -> str:
    """要讀、複製、上傳私密檔案時回傳是哪一類；沒有回空字串。"""
    home = _home()
    cmd = _cmd_of(name, args)
    if cmd:
        cmd = _zip_name_filters(cmd)
        for seg in re.split(r"&&|\|\||;|\||\n", cmd):
            words = seg.split()
            if not words or words[0].lower() in _SECRET_USE:
                continue
            s = _expand(re.sub(r"(?i)(?:-i|identityfile[= ])\s*['\"]?[^\s'\"]+", " ", seg), home).replace("\\", "/")
            why = _match(SECRET_FILES, s)
            if why:
                return why
        return ""
    for v in _strings(args, _CONTENT_ARGS):
        if len(v) < 2000:
            why = _match(SECRET_FILES, _expand(v, home).replace("\\", "/"))
            if why:
                return why
    return ""


# 對外請求帶著金鑰：網址或參數裡有金鑰格式、token= 這類參數、keys.toml 裡的 key
_URL = re.compile(r"(?i)https?://[^\s'\"<>`]+")
_SECRET_PARAM = re.compile(r"(?i)[?&#;](?:api[_-]?key|apikey|key|secret|token|access[_-]?token|access[_-]?key|password|passwd|auth)=[^&#\s]{12,}")


def key_out(name: str, args: dict) -> str:
    from . import redact

    cat = category(name, args)
    if cat not in ("exec", "network", "mcp", "other"):
        return ""
    strs = [_cmd_of(name, args)] if _cmd_of(name, args) else _strings(args)
    fmt = redact._PATTERNS[0][0]
    for s in strs:
        for u in _URL.findall(s):
            if fmt.search(u) or _SECRET_PARAM.search(u):
                return "網址裡有金鑰或 token"
        if cat == "network" and fmt.search(s):
            return "送出的內容裡有金鑰格式"
    known = [k for k in redact._known() if len(k) >= 16]
    if any(k in s for s in strs for k in known):
        return "送出的內容裡有 keys.toml 裡的 key"
    return ""


# 私人資料夾：裡面的檔案要上傳到外部時一律先問（讀取、交給模型看照常）。工作資料夾裡的檔案不算。
PRIVATE_DEFAULT = ["~/Pictures", "~/Videos", "~/Documents", "~/Desktop", "~/Downloads", "~/Music", "~/OneDrive"]
_UPLOAD = re.compile(
    r"\bcurl\b.*(?:\s-F\s|\s--form\b|\s-T\s|--upload-file\b|\s-d\s+@|--data(?:-\w+)?\s+@)|\bwget\b.*--(?:post|body)-file\b"
    r"|\b(?:invoke-webrequest|invoke-restmethod|iwr|irm)\b.*\s-(?:infile|form)\b|(?<![\w-])(?:scp|rsync|sftp|azcopy|smbclient)\b"
    r"|\brclone\s+(?:copy|copyto|sync|move|moveto)\b|\baws\s+s3\s+(?:cp|sync|mv)\b|\bgsutil\s+(?:cp|rsync)\b"
    r"|\bgh\s+(?:release\s+upload|gist\s+create)\b|\brequests\.(?:post|put)\b.*\bfiles\s*=|\.upload(?:_file)?\(", re.I)
_UPLOAD_TOOL = re.compile(r"upload|send|share|post|attach|mail|publish", re.I)


def _win_path(p: str, cwd: str) -> str:
    import os

    p = p.strip("'\"").lstrip("@")
    p = re.sub(r"^\w+=@?", "", p) if re.match(r"^\w+=@", p) else p   # curl -F file=@路徑
    p = p.replace("\\", "/")
    m = re.match(r"^/([a-zA-Z])(/|$)", p)
    if m:
        p = m.group(1) + ":/" + p[3:]
    p = os.path.expanduser(p) if p.startswith("~") else p
    if not (re.match(r"[a-zA-Z]:", p) or p.startswith("/")):
        p = os.path.join(cwd or os.getcwd(), p)
    return os.path.normcase(os.path.normpath(p))


def _under(p: str, d: str) -> bool:
    import os

    return p == d or p.startswith(d.rstrip(os.sep) + os.sep)


def private_upload(name: str, args: dict, cwd: str = "") -> str:
    """要把私人資料夾裡的檔案傳到外部時，回傳第一個這種檔案；沒有回空字串。"""
    cmd = _cmd_of(name, args)
    if cmd:
        if not _UPLOAD.search(cmd):
            return ""
        toks = [t for t in re.split(r"\s+", cmd) if t and not t.startswith("-") and ("/" in t or "\\" in t or "." in t)]
    elif category(name, args) in ("mcp", "other", "network") and _UPLOAD_TOOL.search(name):
        toks = [s for s in _strings(args, _CONTENT_ARGS) if len(s) < 1000]
    else:
        return ""
    remote = re.compile(r"(?i)^[\w.-]+@[\w.-]+:|^https?://|^[a-z]+://|^\w+:(?![\\/])")
    if cmd and re.search(r"(?<![\w-])(?:scp|rsync)\b", cmd) and toks \
            and not remote.search(toks[-1].strip("'\"")) and not re.search(r"\bcurl\b|\bwget\b|\brclone\b|invoke-|\biwr\b|\birm\b", cmd, re.I):
        return ""   # scp／rsync 的最後一個參數是目的地：目的地在本機就是下載
    st = settings()
    dirs = [_win_path(d, "") for d in st["private_dirs"]]
    allow = [_win_path(d, "") for d in st["private_allow"]]
    work = _win_path(str(args.get("workdir") or cwd), "") if (args.get("workdir") or cwd) else ""
    for t in toks:
        if remote.search(t.strip("'\"")):   # 遠端目標，不是本機檔案
            continue
        p = _win_path(t, work)
        if (work and _under(p, work)) or any(_under(p, a) for a in allow):
            continue
        if any(_under(p, d) for d in dirs):
            return p
    return ""


def _ask_timeout(v) -> int:
    """問使用者時等幾秒才略過；0＝一直等，上限一天。"""
    try:
        return max(0, min(86400, int(v)))
    except (TypeError, ValueError):
        return 180


def settings() -> dict:
    from .loader import REG
    p = dict(REG.config.get("permissions") or {})
    custom = {**DEFAULT_CUSTOM, **{k: v for k, v in (p.get("custom") or {}).items() if k in CATS and v in DECISIONS}}
    dm = p.get("default_mode")
    return {
        "default_mode": dm if dm in MODES else "ask",
        "custom": custom,
        "headless": p.get("headless") if p.get("headless") in ("deny", "approve") else "deny",
        "ask_timeout": _ask_timeout(p.get("ask_timeout")),
        "allow_cmds": [str(x).strip() for x in p.get("allow_cmds") or [] if str(x).strip()],
        "deny_cmds": [str(x).strip() for x in p.get("deny_cmds") or [] if str(x).strip()],
        "private_dirs": [str(x).strip() for x in (p["private_dirs"] if "private_dirs" in p else PRIVATE_DEFAULT) if str(x).strip()],
        "private_allow": [str(x).strip() for x in p.get("private_allow") or [] if str(x).strip()],
    }


def category(name: str, args: dict | None = None) -> str:
    if name == "memory":
        # 讀與寫分開算：list 只讀（讀取類），add／replace／remove 會動檔案（寫入類）。
        # 這樣「唯讀」模式或把寫入設成不允許時，模型仍然看得到記憶，只是改不動。
        return "read" if str((args or {}).get("action") or "") == "list" else "write"
    if name in TOOL_CAT:
        return TOOL_CAT[name]
    from .loader import REG
    t = REG.tools.get(name)
    plug = getattr(t, "plugin", "") if t else ""
    if plug == "mcp_client" or name.startswith("mcp_") or "__" in name:
        return "mcp"
    return "other"


def _cmd_of(name: str, args: dict) -> str:
    if name in ("terminal", "Bash"):
        return str(args.get("command") or args.get("cmd") or "")
    return ""


def _match(patterns: list[tuple[str, str]], cmd: str) -> str:
    for pat, why in patterns:
        if re.search(pat, cmd, re.I | re.M):
            return why
    return ""


def _danger_reasons(cmd: str) -> list[str]:
    """危險指令照原文檢查；Python 用字串查內容時，搜尋詞本身不是指令。"""
    hits = [(p, w) for p, w in DANGER if re.search(p, cmd, re.I | re.M)]
    reasons = [w for _, w in hits]
    if not hits or '<<' not in cmd or len(cmd) > 200000:
        return reasons
    start = _PY_HEREDOC.match(cmd)
    if not start or start[0].lstrip().startswith('cat'):
        return reasons
    stop = re.compile(r'^' + re.escape(start['end']) + r'\r?$', re.M).search(cmd, start.end())
    if not stop:
        return reasons
    import ast
    code = cmd[start.end():stop.start()].replace("\r\n", "\n")
    if "\r" in code:
        return reasons
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError):
        return reasons
    # 只略過 '文字' in 變數 左邊的字串，其餘程式碼及結尾後的指令仍逐一檢查。
    rows = code.encode().split(b'\n')
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Compare) and len(node.ops) == 1
                and isinstance(node.ops[0], (ast.In, ast.NotIn)) and isinstance(node.comparators[0], ast.Name)):
            continue
        word = node.left
        if isinstance(word, ast.Constant) and isinstance(word.value, str) and word.lineno == word.end_lineno:
            i = word.lineno - 1
            rows[i] = rows[i][:word.col_offset] + b' ' * (word.end_col_offset - word.col_offset) + rows[i][word.end_col_offset:]
    scan = cmd[:start.end()] + b'\n'.join(rows).decode() + cmd[stop.start():]
    return [w for p, w in hits if re.search(p, scan, re.I | re.M)]


def _prefix_hit(prefixes: list[str], cmd: str) -> str:
    c = " ".join(cmd.strip().split())
    # 有串接（&&、;、|）就不套白名單，免得「git status && rm -rf x」被放行
    if any(sep in c for sep in ("&&", "||", ";", "|", "`", "$(")):
        return ""
    for p in prefixes:
        q = " ".join(p.split())
        if q and (c == q or c.startswith(q + " ")):
            return p
    return ""


def _deny_hit(prefixes: list[str], cmd: str) -> str:
    c = " ".join(cmd.strip().split()).lower()
    for p in prefixes:
        q = " ".join(p.split()).lower()
        if q and q in c:
            return p
    return ""


def decide(mode: str, name: str, args: dict | None, headless: bool = False, cwd: str = "") -> dict:
    """回傳 {decision: auto|ask|deny, category, reason}。"""
    args = args or {}
    cfg = settings()
    mode = mode if mode in MODES else "auto"
    cat = category(name, args)
    table = cfg["custom"] if mode == "custom" else TABLE[mode]
    d = table.get(cat, "ask")
    reason = f"{MODES[mode][0]}：{CATS[cat][0]}{'直接執行' if d == 'auto' else '先問' if d == 'ask' else '不允許'}"
    sec = secret_file(name, args, cwd)
    if sec:
        return {"decision": "deny", "category": cat, "reason": f"不能讀取私密檔案（{sec}）", "hard": True}
    cmd = _cmd_of(name, args)
    if cmd:
        hard = hard_block(cmd, str(args.get("workdir") or cwd or ""))
        if hard:
            return {"decision": "deny", "category": cat, "reason": f"絕對禁止的指令（{hard}）", "hard": True}
        bad = _deny_hit(cfg["deny_cmds"], cmd)
        if bad:
            return {"decision": "deny", "category": cat, "reason": f"指令黑名單：{bad}"}
        if d == "ask":
            ok = _prefix_hit(cfg["allow_cmds"], cmd)
            if ok:
                d, reason = "auto", f"指令白名單：{ok}"
        if d == "auto" and mode != "auto":   # 全自動就是全放行
            whys = _danger_reasons(cmd)
            # 只是刪工作資料夾裡面的東西（rm -rf build 這類）不用問；刪到外面或看不出來照樣問
            if whys and not (set(whys) <= _DEL_DANGER and _inside_only(cmd, str(args.get("workdir") or cwd or ""))):
                d, reason = "ask", f"危險指令：{whys[0]}"
    leak = key_out(name, args) if d != "deny" else ""
    if not leak and d != "deny":
        pf = private_upload(name, args, cwd)
        if pf:
            leak = f"要把私人資料夾的檔案傳到外部（{pf}）"
    if leak:   # 任何模式都要你親自看過，「這個對話都允許」、自動審核也不放
        if headless:
            return {"decision": "deny", "category": cat, "reason": f"{leak}，排程等無人值守的對話直接擋下"}
        return {"decision": "ask", "category": cat, "reason": f"{leak}，要你確認才送出", "force": True}
    if d == "ask" and headless:
        d = "auto" if cfg["headless"] == "approve" else "deny"
        reason += "（排程等無人值守的對話，" + ("直接放行）" if d == "auto" else "沒人能確認，直接擋下）")
    return {"decision": d, "category": cat, "reason": reason}


def describe(mode: str) -> str:
    """給模型看的一句話：這個權限模式下哪些類別直接做、要等同意、會被擋。"""
    tb = settings()["custom"] if mode == "custom" else TABLE.get(mode, TABLE["auto"])
    g = {d: [CATS[c][0] for c in CATS if tb.get(c) == d] for d in DECISIONS}
    parts = [f"工具權限是「{MODES.get(mode, MODES['auto'])[0]}」"]
    if g["auto"]:
        parts.append("直接執行：" + "、".join(g["auto"]))
    if g["ask"]:
        parts.append("要等使用者按允許：" + "、".join(g["ask"]))
    if g["deny"]:
        parts.append("一律擋下，不要呼叫：" + "、".join(g["deny"]))
    return "；".join(parts) + "。"


def loosened(old: str, new: str) -> list[str]:
    """從 old 換到 new 之後，原本被擋或要確認、現在直接執行的類別名稱。"""
    def tb(m):
        return settings()["custom"] if m == "custom" else TABLE.get(m, TABLE["auto"])
    a, b = tb(old), tb(new)
    return [CATS[c][0] for c in CATS if a.get(c) in ("deny", "ask") and b.get(c) == "auto"]


def public() -> dict:
    return {"cats": CATS, "modes": MODES, "table": TABLE, "settings": settings(),
            "danger": [w for _, w in DANGER], "hardline": sorted({w for _, w in HARDLINE} | {HARD_DEL} | {f"讀取{w}" for _, w in SECRET_FILES})}
