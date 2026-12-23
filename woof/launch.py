"""外部服務要用的程式沒開時幫忙開起來，用完再關掉。

開啟：看連接埠有沒有人在聽、同一個程式是不是已經開著，沒有才開。
關閉：每開一個程式就放一個獨立的看守程序（這個檔直接執行），閒置太久或 WOOF 結束時，先存檔，再用跟按 ✕ 一樣的方式關掉。
存檔走同一個 MCP 服務的工具（見 SAVERS）；沒列在裡面的程式，有沒存的檔案時由程式自己問。
使用者自己開的程式沒有看守，不會被關。看守程序不載入 WOOF。
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import shlex
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path

IS_WIN = os.name == "nt"
HOST = os.getpid()        # 這個程序結束＝WOOF 關了（桌面版由 __main__ 換成視窗那個程序）
MARK = "launch="          # 伺服器清單裡的欄位：名稱 | 指令 | launch=連接埠 "程式" 參數…


def split(text: str) -> list[str]:
    """Windows 的反斜線是路徑的一部分，不當跳脫字元。"""
    argv = shlex.split(text, posix=False)
    return [v[1:-1] if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'" else v for v in argv]


def parse(line: str) -> dict | None:
    """從伺服器清單的一行讀出要先開的程式；沒設就是 None。"""
    for part in line.split("|")[2:]:
        m = re.match(re.escape(MARK) + r"(\d+)\s+(.+)", part.strip())
        if m:
            return {"port": int(m[1]), "command": m[2].strip()}
    return None


def put(line: str, command: str, port: int) -> str:
    """換掉一行裡要先開的程式；command 空白＝拿掉。"""
    parts = [p.strip() for p in line.split("|")]
    parts = parts[:2] + [p for p in parts[2:] if not p.startswith(MARK)]
    if command:
        parts.append(f"{MARK}{port} {command}")
    return " | ".join(parts)


def listening(port: int) -> bool:
    """本機有沒有程式在聽這個連接埠。"""
    if not IS_WIN:
        with socket.socket() as s:
            s.settimeout(.5)
            return s.connect_ex(("127.0.0.1", port)) == 0
    return owner(port) is not None


def owner(port: int) -> int | None:
    """在聽這個連接埠的程序編號。直接查系統的表，不用真的連過去打擾對方。"""
    query = ctypes.WinDLL("iphlpapi").GetExtendedTcpTable
    for family, row, offset in ((2, 24, 8), (23, 56, 20)):      # IPv4、IPv6；程序編號在每列最後
        size = ctypes.c_ulong(0)
        query(None, ctypes.byref(size), False, family, 3, 0)    # 3＝只列正在聽的
        for _ in range(4):
            buf = ctypes.create_string_buffer(size.value)
            code = query(buf, ctypes.byref(size), False, family, 3, 0)
            if code != 122:                                     # 122＝表剛好變大，照新大小再查
                break
        if code:
            continue
        for i in range(struct.unpack_from("<I", buf)[0]):
            if struct.unpack_from(">H", buf, 4 + i * row + offset)[0] == port:
                return struct.unpack_from("<I", buf, 4 + (i + 1) * row - 4)[0]
    return None


def _kernel():
    from ctypes import wintypes as w
    k = ctypes.WinDLL("kernel32")
    k.OpenProcess.restype = w.HANDLE
    k.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    k.CloseHandle.argtypes = [w.HANDLE]
    k.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
    k.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)]
    return k


def _windows() -> list[tuple[int, int]]:
    """看得到的視窗：（視窗, 程序編號）"""
    from ctypes import wintypes as w
    user, out = ctypes.WinDLL("user32"), []

    @ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    def each(hwnd, _):
        if user.IsWindowVisible(w.HWND(hwnd)):
            pid = w.DWORD()
            user.GetWindowThreadProcessId(w.HWND(hwnd), ctypes.byref(pid))
            out.append((hwnd, pid.value))
        return True

    user.EnumWindows(each, 0)
    return out


def opened(exe: str) -> bool:
    """同一個程式是不是已經開著視窗。在背景跑的（例如算圖）沒有視窗，不算。"""
    if not IS_WIN:
        return False
    from ctypes import wintypes as w
    kernel = _kernel()
    want = os.path.normcase(os.path.abspath(exe))
    for pid in {pid for _, pid in _windows()}:
        h = kernel.OpenProcess(0x1000, False, pid)              # 只查名稱
        if not h:
            continue
        try:
            buf, n = ctypes.create_unicode_buffer(32768), w.DWORD(32768)
            if kernel.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)) and os.path.normcase(buf.value) == want:
                return True
        finally:
            kernel.CloseHandle(h)
    return False


# 中間隔一個馬上結束的程序：WOOF 結束時會強制砍掉自己開的整棵程序樹，這樣開的程式不在樹裡，由看守程序好好關，沒存的作品不會消失
_CHILD = """import json,os,subprocess,sys
a=json.loads(sys.argv[1]);k=dict(stdin=-3,stdout=-3,stderr=-3,close_fds=True,cwd=os.path.dirname(a[0]) or None)
if os.name!='nt':p=subprocess.Popen(a,start_new_session=True,**k)
else:
    try:p=subprocess.Popen(a,creationflags=0x9000000,**k)
    except PermissionError:p=subprocess.Popen(a,creationflags=0x8000000,**k)
print(p.pid)
"""


def start(argv: list[str]) -> int:
    """在 WOOF 的程序樹外面開啟程式，回傳程序編號。開不起來就丟 OSError。"""
    done = subprocess.run([sys.executable, "-I", "-c", _CHILD, json.dumps(argv)], stdin=subprocess.DEVNULL,
                          capture_output=True, timeout=30, creationflags=0x8000000 if IS_WIN else 0)
    if done.returncode:
        lines = done.stderr.decode("utf8", "replace").strip().splitlines()
        raise OSError(lines[-1] if lines else "程式沒有開起來")
    return int(done.stdout)


# ---------------------------------------------------------------- 用完關掉
def _note(port: int) -> Path:
    """WOOF 和看守程序共用的紀錄：last 上次使用、busy 正在執行、idle 閒置幾秒關（0＝不因閒置關）"""
    from woof.config import BASE_DATA
    return BASE_DATA / "mcp_apps" / f"{port}.json"


BLENDER_SAVE = '''import bpy, os, time
if any(bpy.app.is_job_running(j) for j in ("RENDER", "OBJECT_BAKE")):
    result = {"working": True}
else:
    path = bpy.data.filepath
    if path and os.access(path, os.W_OK):
        bpy.ops.wm.save_mainfile()
    else:
        os.makedirs(FOLDER, exist_ok=True)
        path = os.path.join(FOLDER, time.strftime("Blender %Y%m%d-%H%M%S.blend"))
        bpy.ops.wm.save_as_mainfile(filepath=path)
    result = {"saved": path}
'''
# 關閉前怎麼存檔：服務有這個工具就用它。要回傳 {"saved": 路徑}；還在算圖就回傳 {"working": true}，等下次再關
SAVERS = {"execute_blender_code": lambda folder: {"code": f"FOLDER = {folder!r}\n" + BLENDER_SAVE}}


def saver(spec: dict, tools: list[str]) -> dict | None:
    """這個服務關閉前要呼叫的存檔工具；沒有就是 None。"""
    from woof.workspace import default_workdir
    folder = os.path.join(default_workdir(), "自動存檔")
    return next(({"spec": spec, "tool": t, "args": SAVERS[t](folder)} for t in tools if t in SAVERS), None)


def last_saved(port: int) -> str:
    """上次關閉前存到哪裡；讀過就清掉。"""
    path = _note(port).with_suffix(".saved")
    try:
        text = path.read_text("utf8")
        path.unlink()
        return text
    except OSError:
        return ""


def guard(pid: int, port: int, idle: float, save: dict | None = None, step: float = 5) -> None:
    """替剛開的程式放一個看守程序。"""
    if not IS_WIN:
        return
    path = _note(port)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"last": time.time(), "busy": True, "idle": idle}), "utf8")
    start([sys.executable, "-I", os.path.abspath(__file__),
           json.dumps({"pid": pid, "port": port, "host": HOST, "note": str(path), "save": save, "step": step})])


def mark(port: int, **change) -> None:
    """更新紀錄；不是 WOOF 開的就沒有紀錄，什麼都不做。"""
    path = _note(port)
    try:
        path.write_text(json.dumps({**json.loads(path.read_text("utf8")), **change}), "utf8") if path.exists() else None
    except (OSError, ValueError):
        pass


def _using(pid: int) -> bool:
    """使用者正在用：它在最前面，而且一分鐘內動過鍵盤滑鼠。"""
    from ctypes import wintypes as w
    user = ctypes.WinDLL("user32")
    user.GetForegroundWindow.restype = w.HWND
    front = w.DWORD()
    user.GetWindowThreadProcessId(w.HWND(user.GetForegroundWindow()), ctypes.byref(front))
    info = (ctypes.c_uint32 * 2)(8, 0)                          # LASTINPUTINFO
    user.GetLastInputInfo(info)
    idle = (ctypes.WinDLL("kernel32").GetTickCount() - info[1]) & 0xFFFFFFFF
    return front.value == pid and idle < 60000


def _close(pid: int) -> None:
    """跟按 ✕ 一樣：沒存檔時由程式自己問，不強制結束。"""
    from ctypes import wintypes as w
    for hwnd, p in _windows():
        if p == pid:
            ctypes.WinDLL("user32").PostMessageW(w.HWND(hwnd), 0x10, w.WPARAM(0), w.LPARAM(0))


def _save(o: dict) -> str:
    """呼叫服務的存檔工具。回傳 saved（存好了）、working（還在算圖）；沒成功丟例外。"""
    import asyncio
    from mcp import Client, StdioServerParameters
    spec = o["save"]["spec"]

    async def run():
        async with Client(spec.get("url") or StdioServerParameters(command=spec["command"], args=spec["args"])) as c:
            r = await c.call_tool(o["save"]["tool"], o["save"]["args"])
            return r.is_error, " ".join(getattr(b, "text", None) or "" for b in r.content or [])

    async def limited():
        return await asyncio.wait_for(run(), 120)

    bad, text = asyncio.run(limited())
    if not bad and re.search(r'"working":\s*true', text):
        return "working"
    m = None if bad else re.search(r'"saved":\s*("(?:[^"\\]|\\.)*")', text)
    if not m:
        raise RuntimeError(text[:500] or "沒有回傳存檔位置")
    Path(o["note"]).with_suffix(".saved").write_text(json.loads(m[1]), "utf8")
    return "saved"


def _guard(o: dict) -> None:
    k, note = _kernel(), Path(o["note"])

    def gone(h):
        return not h or k.WaitForSingleObject(h, 0) == 0

    def read():
        try:
            return json.loads(note.read_text("utf8"))
        except (OSError, ValueError):
            return state                                        # 剛好在寫，下一輪再讀

    def store():
        """能不能關了：存好，或這個程式沒有存檔工具（由它自己問）。"""
        try:
            return not o.get("save") or _save(o) == "saved"
        except Exception as exc:
            note.with_suffix(".error").write_text(f"{time.ctime()} {type(exc).__name__}: {exc}", "utf8")
            return False

    wait = 0x100000                                             # 只用來等它結束
    host, pid = k.OpenProcess(wait, False, o["host"]), o["pid"]
    app, found = k.OpenProcess(wait, False, pid), False
    begun = last = time.time()
    asked, state = 0.0, {}
    while True:
        time.sleep(o["step"])
        now = time.time()
        if not found and (real := owner(o["port"])):            # 有些程式先開啟動器，真正的本體是在聽連接埠的那個
            found = True
            if real != pid:
                pid, app = real, k.OpenProcess(wait, False, real)
        if gone(app) and (found or now - begun > 120):
            break
        state = read()
        last = max(last, state.get("last") or 0, now if _using(pid) else 0)
        if gone(host):
            if store():                                         # 沒存成或還在算圖就留著不關，寧可不關也不弄丟
                _close(pid)
            break
        idle = state.get("idle") or 0
        if idle and not state.get("busy") and now - last >= idle and asked < last:
            ok, state = store(), read()
            if (state.get("last") or 0) > last or state.get("busy"):
                continue                                        # 存檔時剛好又有人來用
            if ok:
                _close(pid)
                asked = time.time()                             # 還開著＝它在問使用者；有人再用過才會再關一次
            else:
                last = time.time()                              # 還在算圖或沒存成：再等一輪
    note.unlink(missing_ok=True)


if __name__ == "__main__":
    _guard(json.loads(sys.argv[1]))
