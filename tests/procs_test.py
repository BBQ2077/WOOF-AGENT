"""指令任務的結束：Git Bash 的管線程序 Windows 父程序很快就不在，按結束也要整個收掉"""
import os
import subprocess
import sys
import tempfile
import time
import unittest

TMP = os.environ.get("WOOF_DATA") or tempfile.mkdtemp(prefix="woof_test_")
os.environ["WOOF_DATA"] = TMP

from woof import procs  # noqa: E402


def _alive(tag: str) -> list[int]:
    """命令列含 tag 的 sleep 程序"""
    out = subprocess.run(["powershell.exe", "-NoProfile", "-Command",
                          f"Get-CimInstance Win32_Process -Filter \"Name='sleep.exe'\" | "
                          f"Where-Object {{ $_.CommandLine -like '*{tag}*' }} | ForEach-Object {{ $_.ProcessId }}"],
                         capture_output=True, text=True, creationflags=subprocess.CREATE_NO_WINDOW).stdout
    return [int(x) for x in out.split()]


def _kill(pids: list[int]) -> None:
    for p in pids:
        subprocess.run(["taskkill", "/F", "/PID", str(p)], capture_output=True)


@unittest.skipUnless(sys.platform == "win32" and procs.BASH, "Windows＋Git Bash")
class StopTask(unittest.TestCase):
    def test_stop_kills_pipeline(self):
        tag = "37.5"
        t = procs.start_command(f"sleep {tag} | cat", os.getcwd())
        try:
            time.sleep(2)                                            # 中間程序結束、父子關係斷掉
            self.assertTrue(_alive(tag))
            self.assertTrue(procs.stop_task(t.id))
            for _ in range(50):
                if t.ended is not None:
                    break
                time.sleep(0.1)
            self.assertIsNotNone(t.ended, "按結束後 5 秒還在執行中")
            self.assertTrue(t.killed)
            self.assertEqual(_alive(tag), [])
        finally:
            _kill(_alive(tag))

    def test_own_background_survives(self):
        tag = "41.5"
        t = procs.start_command(f"nohup sleep {tag} >/dev/null 2>&1 & echo started", os.getcwd())
        try:
            for _ in range(100):
                if t.ended is not None:
                    break
                time.sleep(0.1)
            self.assertIsNotNone(t.ended)
            self.assertEqual(t.exit_code, 0)
            time.sleep(0.5)
            self.assertTrue(_alive(tag))                             # 指令自己放到背景的照常留著
            self.assertNotIn(t.proc.pid, procs._own)                 # 它自己的 Job 已經關掉
        finally:
            _kill(_alive(tag))

    def test_spawn_releases_job(self):
        p = procs.spawn([procs.BASH, "-c", "echo hi"])
        self.assertEqual(p.communicate()[0].strip(), b"hi")
        for _ in range(30):
            if p.pid not in procs._own:
                break
            time.sleep(0.1)
        self.assertNotIn(p.pid, procs._own)


if __name__ == "__main__":
    unittest.main()
