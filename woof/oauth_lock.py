"""授權檔的寫入鎖。由作業系統在行程結束時釋放。"""
import contextlib
import os
import time


@contextlib.contextmanager
def exclusive(path, timeout):
    if os.name == "nt":
        import msvcrt
    else:
        import fcntl
    deadline = time.monotonic() + timeout
    with path.open("a+b") as stream:
        stream.seek(0)
        while True:
            try:
                if os.name == "nt":
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise TimeoutError("另一個 WOOF 正在更新授權，請稍後再試") from exc
                time.sleep(0.05)
        try:
            yield
        finally:
            if os.name == "nt":
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_UN)
