"""程序管理：Windows Job Object、整棵程序樹結束、背景任務。

所有由 WOOF 啟動的子程序都放進同一個 Job Object，並設定
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE：後端程序一結束（不論正常或被殺），
Windows 會自動結束 Job 內所有程序，不會留下孤兒。
"""
from __future__ import annotations

import asyncio
import ctypes
import json
import os
import subprocess
import sys
import threading
import time
import uuid
from ctypes import wintypes
from dataclasses import dataclass, field
from pathlib import Path

from .config import DATA

IS_WIN = sys.platform == "win32"
LOGS = DATA / "logs"
LOGS.mkdir(exist_ok=True)

# ---------------------------------------------------------------- Job Object
_job = None

if IS_WIN:
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [(n, ctypes.c_ulonglong) for n in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class _BASIC_LIMIT(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _EXT_LIMIT(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BASIC_LIMIT),
            ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    _k32.CreateJobObjectW.restype = wintypes.HANDLE
    _k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    _k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    _k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]

    def _make_job():
        job = _k32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = _EXT_LIMIT()
        info.BasicLimitInformation.LimitFlags = 0x2000  # KILL_ON_JOB_CLOSE
        ok = _k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))
        return job if ok else None

    _job = _make_job()

    _k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _ntdll = ctypes.WinDLL("ntdll")
    _ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]

# 每個程序自己的 Job（pid → handle）：Git Bash（MSYS2）經過很快就結束的中間程序開指令，
# 真正在跑的 du、find 等 Windows 父程序早就不在，taskkill /T 順著父子關係找不到它們；
# 同一個 Job 裡的程序不管父程序在不在都跑不出去，結束時整個 Job 一起終止。
# 不設 KILL_ON_JOB_CLOSE：指令自己用 & 放到背景的程序，bash 結束後照常留著（WOOF 關閉時由 _job 收掉）。
_own: dict[int, int] = {}
_own_lock = threading.Lock()


def _own_job(h: int, pid: int) -> None:
    """h 先放進 WOOF 的 Job，再放進自己的 Job（巢狀在 WOOF 的 Job 底下）"""
    if _job is not None:
        _k32.AssignProcessToJobObject(_job, h)
    j = _k32.CreateJobObjectW(None, None)
    if j:
        if _k32.AssignProcessToJobObject(j, h):
            with _own_lock:
                _own[pid] = j
        else:
            _k32.CloseHandle(j)


def _assign(proc: subprocess.Popen) -> None:
    """proc 是暫停狀態開的：放進 Job 後才恢復，子程序不會搶在放進去之前跑掉"""
    if not IS_WIN:
        return
    try:
        _own_job(int(proc._handle), proc.pid)  # type: ignore[attr-defined]
    except Exception:
        pass
    finally:
        _ntdll.NtResumeProcess(int(proc._handle))  # type: ignore[attr-defined]


def release(pid: int) -> None:
    """程序結束了，關掉它自己的 Job（不會殺到它留在背景的程序）"""
    if IS_WIN:
        with _own_lock:
            j = _own.pop(pid, None)
        if j:
            _k32.CloseHandle(j)


def assign_pid(pid: int) -> None:
    """把不是用 Popen 開的程序（例如終端機面板的 PTY）也放進 Job，後端結束時一起收掉、關閉時整個 Job 終止。"""
    if IS_WIN and pid:
        h = _k32.OpenProcess(0x0100 | 0x0001, False, int(pid))  # SET_QUOTA | TERMINATE
        if h:
            try:
                _own_job(h, int(pid))
            finally:
                _k32.CloseHandle(h)


def kill_tree(pid: int) -> None:
    """結束整棵程序樹，不只外層 shell：有自己的 Job 就整個 Job 終止，再用 taskkill /T 補一次。"""
    if IS_WIN:
        with _own_lock:
            j = _own.pop(pid, None)
        if j:
            _k32.TerminateJobObject(j, 1)
            _k32.CloseHandle(j)
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)],
                       capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    else:
        try:
            os.killpg(os.getpgid(pid), 9)
        except Exception:
            pass


_FONTS_CONF = """<?xml version="1.0"?>
<!DOCTYPE fontconfig SYSTEM "fonts.dtd">
<fontconfig>
  <dir>WINDOWSFONTDIR</dir>
  <dir>WINDOWSUSERFONTDIR</dir>
  <cachedir>{cache}</cachedir>
  <alias><family>sans-serif</family><prefer><family>Microsoft JhengHei</family><family>Arial</family></prefer></alias>
  <alias><family>Sans</family><prefer><family>Microsoft JhengHei</family><family>Arial</family></prefer></alias>
  <alias><family>serif</family><prefer><family>Times New Roman</family><family>MingLiU</family></prefer></alias>
  <alias><family>monospace</family><prefer><family>Consolas</family><family>MingLiU</family></prefer></alias>
</fontconfig>
"""


def font_env() -> dict:
    """Windows 上 ffmpeg 等程式內附的 fontconfig 沒有設定檔，drawtext／subtitles 不指定字型檔就找不到字型而當掉。
    沒設 FONTCONFIG_FILE／FONTCONFIG_PATH 時，給 WOOF 跑的指令一份指向 Windows 字型資料夾的設定（快取放 data/fontconfig）。"""
    if not IS_WIN or os.environ.get("FONTCONFIG_FILE") or os.environ.get("FONTCONFIG_PATH"):
        return {}
    d = DATA / "fontconfig"
    f = d / "fonts.conf"
    text = _FONTS_CONF.format(cache=(d / "cache").as_posix())
    try:
        if not f.is_file() or f.read_text(encoding="utf-8") != text:
            d.mkdir(parents=True, exist_ok=True)
            f.write_text(text, encoding="utf-8")
    except OSError:
        return {}
    return {"FONTCONFIG_FILE": str(f)}


def find_bash() -> str:
    for p in (r"C:\Program Files\Git\bin\bash.exe", r"C:\Program Files (x86)\Git\bin\bash.exe"):
        if Path(p).exists():
            return p
    return "bash"


BASH = find_bash()


def spawn(argv: list[str], cwd: str | None = None, env: dict | None = None,
          stdin: bool = False) -> subprocess.Popen:
    kw: dict = {}
    if IS_WIN:
        kw["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP | 0x4   # CREATE_SUSPENDED，見 _assign
    else:
        kw["start_new_session"] = True
    e = {**os.environ, **font_env()}
    e.setdefault("PYTHONIOENCODING", "utf-8")
    e["PYTHONUNBUFFERED"] = "1"
    if env:
        e.update(env)
    proc = subprocess.Popen(
        argv, cwd=cwd, env=e,
        stdin=subprocess.PIPE if stdin else subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **kw,
    )
    _assign(proc)
    if IS_WIN:
        threading.Thread(target=lambda: (proc.wait(), release(proc.pid)), daemon=True).start()
    return proc


# ---------------------------------------------------------------- 執行指令
@dataclass
class Task:
    id: str
    command: str
    cwd: str
    session_id: str | None
    proc: subprocess.Popen
    log_path: Path
    started: float = field(default_factory=time.time)
    ended: float | None = None
    exit_code: int | None = None
    background: bool = False
    killed: bool = False
    tail: list[str] = field(default_factory=list)
    # 背景指令結束時通知對話（terminal 插件設定）；seen_end＝模型已經看過結束結果，不用再通知
    notify: bool = False
    seen_end: bool = False
    on_exit: list = field(default_factory=list)

    def info(self) -> dict:
        return {
            "id": self.id, "command": self.command, "cwd": self.cwd, "pid": self.proc.pid,
            "session_id": self.session_id, "started": self.started, "ended": self.ended,
            "exit_code": self.exit_code, "background": self.background, "killed": self.killed,
            "running": self.ended is None, "tail": "".join(self.tail[-20:]),
        }


TASKS: dict[str, Task] = {}
_fin_lock = threading.Lock()


def _finish(task: Task, code: int) -> None:
    """標成結束、通知（只做一次：讀完輸出或 stop_task 等不到輸出結束，誰先到誰做）"""
    with _fin_lock:
        if task.ended is not None:
            return
        task.exit_code, task.ended = code, time.time()
    for cb in list(task.on_exit):
        try:
            cb(task)
        except Exception:
            pass


def _decode(b: bytes) -> str:
    for enc in ("utf-8", "cp950"):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode("utf-8", "replace")


# Git Bash 從命令列收指令有兩個坑，都不會報錯：超過約 8192 字後面整段不見；連續兩個反斜線會少一個。
# 引號要跳脫會再變長，所以長度提早改走檔案
LONG_COMMAND = 4000
_RUN_FILE = '_c=$(<"$1") || exit 1; rm -f "$1"; shift; eval "$_c"'


def shell_argv(command: str, tid: str) -> list[str]:
    """長指令、含反斜線的指令先寫成檔案，bash 讀進去就刪掉檔案再執行。"""
    if len(command) <= LONG_COMMAND and "\\" not in command:
        return [BASH, "-c", command]
    f = LOGS / f"cmd_{tid}.sh"
    f.write_bytes(command.encode("utf-8", "replace"))
    return [BASH, "-c", _RUN_FILE, "bash", f.as_posix()]


def start_command(command: str, cwd: str, session_id: str | None = None,
                  on_line=None) -> Task:
    tid = uuid.uuid4().hex[:8]
    log_path = LOGS / f"task_{tid}.log"
    proc = spawn(shell_argv(command, tid), cwd=cwd)
    task = Task(id=tid, command=command, cwd=cwd, session_id=session_id, proc=proc, log_path=log_path)
    TASKS[tid] = task

    def reader():
        with log_path.open("w", encoding="utf-8") as lf:
            assert proc.stdout is not None
            for raw in iter(proc.stdout.readline, b""):
                line = _decode(raw)
                lf.write(line)
                lf.flush()
                task.tail.append(line)
                if len(task.tail) > 400:
                    del task.tail[:200]
                if on_line:
                    try:
                        on_line(line)
                    except Exception:
                        pass
        _finish(task, proc.wait())

    threading.Thread(target=reader, daemon=True).start()
    return task


async def wait_task(task: Task, timeout: float) -> bool:
    """等到結束或逾時；回傳是否已結束。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if task.ended is not None:
            return True
        await asyncio.sleep(0.1)
    return task.ended is not None


def stop_task(tid: str) -> bool:
    t = TASKS.get(tid)
    if not t or t.ended is not None:
        return False
    t.killed = True
    kill_tree(t.proc.pid)

    def settle() -> None:
        # 還有漏網的程序握著輸出管線：3 秒後直接標成結束、關掉管線，任務不會一直卡在執行中
        deadline = time.time() + 3
        while time.time() < deadline and t.ended is None:
            time.sleep(0.1)
        if t.ended is None:
            try:
                code = t.proc.wait(1)
            except Exception:
                code = -1
            _finish(t, code)

    threading.Thread(target=settle, daemon=True).start()
    return True


def stop_session_tasks(session_id: str, include_background: bool = False) -> None:
    for t in list(TASKS.values()):
        if t.session_id == session_id and t.ended is None and (include_background or not t.background):
            stop_task(t.id)


def _pending_file() -> Path:
    return DATA / "bg_procs.json"


_pending_lock = threading.Lock()


def _pending_edit(fn) -> dict:
    with _pending_lock:
        f = _pending_file()
        try:
            d = json.loads(f.read_text(encoding="utf-8")) or {}
        except FileNotFoundError:
            d = {}
        except Exception:
            d = {}
        fn(d)
        try:
            if d:
                tmp = f.with_suffix(".tmp")
                tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, f)
            else:
                f.unlink(missing_ok=True)
        except Exception:
            pass
        return d


def remember(task: Task) -> None:
    """要在結束時通知對話的背景指令記到磁碟：程式重開時它會跟著被結束，開程式後要告訴那個對話，不能讓它空等通知。"""
    _pending_edit(lambda d: d.__setitem__(task.id, {"session_id": task.session_id, "command": task.command,
                                                    "started": task.started, "log": str(task.log_path)}))


def forget(tid: str) -> None:
    _pending_edit(lambda d: d.pop(tid, None))


def take_pending() -> dict:
    """開程式時拿出上次還沒通知的背景指令（拿了就清掉）。"""
    out: dict = {}
    _pending_edit(lambda d: (out.update(d), d.clear()))
    return out


def read_log(task: Task) -> str:
    try:
        return task.log_path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return ""
