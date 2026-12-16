"""Windows 隨附的 .NET 編譯器建置本機元件助手。每一批結束就收回程序。"""
import json
import os
from pathlib import Path
import subprocess as sp
import tempfile
import threading
import time

_BUILD = threading.Lock()
_folder = None


def helper():
    global _folder
    from woof.config import DATA
    with _BUILD:
        if _folder is not None:
            return Path(_folder.name) / 'Window.exe'
        root = Path(os.environ['SystemRoot'])
        net = root / 'Microsoft.NET'
        fx = net / 'Framework64' / 'v4.0.30319'
        meta = root / 'System32' / 'WinMetadata'
        gac = net / 'assembly' / 'GAC_MSIL'
        source = Path(__file__).resolve().parent
        refs = [fx / 'System.Web.Extensions.dll']
        refs += [fx / 'WPF' / (name + '.dll') for name in ('WindowsBase','UIAutomationClient','UIAutomationTypes')]
        refs += [meta / f'Windows.{n}.winmd' for n in ('Graphics','Foundation','Storage')]
        for name in ('System.Runtime','System.Runtime.InteropServices.WindowsRuntime','System.Runtime.WindowsRuntime'):
            ref = next((gac / name).glob('*/' + name + '.dll'), None)
            if not ref:
                raise RuntimeError(f'請確認 Windows .NET Framework 的 {name} 元件')
            refs.append(ref)
        DATA.mkdir(exist_ok=True, parents=True)
        temp = tempfile.TemporaryDirectory(dir=DATA, prefix='window-', ignore_cleanup_errors=True)
        dst = Path(temp.name).resolve() / 'Window.exe'
        cmd = [fx / 'csc.exe', '/nologo','/target:exe','/optimize+','/codepage:65001','/out:'+str(dst),
               *('/r:'+str(r) for r in refs), source/'Capture.cs', source/'Controls.cs']
        p = sp.run(cmd, cwd=temp.name, capture_output=True, timeout=20, creationflags=sp.CREATE_NO_WINDOW,
                   env={**os.environ,'TEMP':temp.name,'TMP':temp.name})
        if p.returncode:
            raise RuntimeError('視窗元件建置：' + (p.stdout+p.stderr).decode('mbcs','replace')[:600])
        _folder = temp
        return dst


class Native:
    def __init__(self, check):
        self.check = check
        exe = helper()
        self.p = sp.Popen([exe], cwd=exe.parent, stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.DEVNULL,
                          creationflags=sp.CREATE_NO_WINDOW)

    def close(self):
        if self.p.poll() is None:
            self.p.kill()
        self.p.wait(timeout=3)
        self.p.stdin.close()
        self.p.stdout.close()

    def call(self, op, timeout=6, **params):
        self.check()
        msg = json.dumps(dict(params, op=op), ensure_ascii=True).encode() + b'\n'
        result = []
        def exchange():
            try:
                self.p.stdin.write(msg)
                self.p.stdin.flush()
                read = self.p.stdout.read
                length = int.from_bytes(read(4), 'little')
                if not 0 < length <= 8*1024*1024:
                    raise RuntimeError('視窗助手已結束，請重新觀察')
                reply = json.loads(read(length))
                if isinstance(reply, dict) and 'error' in reply:
                    raise RuntimeError(reply['error'])
                if op == 'capture':
                    from PIL import Image
                    size = reply['width'], reply['height']
                    raw = read(size[0]*size[1]*4)
                    reply = Image.frombytes('RGB',size,raw,'raw','BGRX')
                result.append(reply)
            except Exception as e:
                result.append(e)
        worker = threading.Thread(target=exchange, daemon=True)
        end = time.monotonic()+timeout
        worker.start()
        try:
            while worker.is_alive():
                self.check()
                if time.monotonic() >= end:
                    raise TimeoutError('等待視窗回應逾時，請重新確認進度')
                worker.join(.03)
        except BaseException:
            self.p.kill()
            worker.join(2)
            raise
        if isinstance(result[0],Exception):
            raise result[0]
        return result[0]
