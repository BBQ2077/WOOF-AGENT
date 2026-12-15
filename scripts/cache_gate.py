"""用要推的提交或要上傳的 B 包，離線檢查 WOOF 的快取。"""
import argparse
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import tomllib
import zipfile

ROOT = Path(__file__).resolve().parents[1]
CASES = {
    'cache_prefix_test.Prefix': (
        '分頁切換與背景工具變動沿用原定義', '壓縮沿用的首份清單獨立於插件',
        '主動立即切換只重建一次', 'MCP重連與搜尋清單', '系統提示詞跨回合與壓縮',
        'Astra連續五張截圖跨回合', 'DeepSeek連續五張截圖跨回合'),
    'unit_test.FrozenTools': ('global_toggle_keeps_list', '沒有橋接工具也保留清單直到壓縮', 'overview_marks_bridge'),
    'chatgpt_plan_test.Provider': (
        'gpt63_developer_and_completed_reasoning', 'cache_affinity_and_ordered_replay',
        'cache_scope_and_manual_overrides', 'replay_isolation_and_echo_settings', 'context_rejected_preserves_effort'),
    'compact_test.Flow': ('appended_to_last_request', 'new_messages_after_last_request_appended', 'manual_tidies_with_edits'),
    'compact_test.Background': ('Astra_十九萬輸入延續同一份歷史', 'Astra_到門檻直接摘要', 'Astra_自訂門檻優先'),
}
REQUIRED = [f'{group}.test_{case}' for group, names in CASES.items() for case in names]


def run_suite():
    import unittest
    src = Path.cwd()
    data = src.parent / 'data'
    if (not sys.flags.isolated or src.name != 'src' or not src.parent.name.startswith('check-')
            or data != Path(os.environ['WOOF_DATA']).resolve() or not data.is_dir()):
        raise RuntimeError('請從發版檢查入口執行')

    def local_only(event, args):
        if event in ('socket.connect', 'socket.getaddrinfo', 'socket.sendto', 'socket.bind'):
            addr = args[0] if event == 'socket.getaddrinfo' else args[1]
            host = addr[0] if isinstance(addr, tuple) else addr
            if host not in ('localhost', '127.0.0.1', '::1'):
                raise PermissionError('快取測試只使用本機連線')
    sys.addaudithook(local_only)
    sys.path[:0] = [str(src), str(src / 'tests')]
    tests = unittest.defaultTestLoader.loadTestsFromNames(REQUIRED)
    passed = []

    class Result(unittest.TextTestResult):
        def addSuccess(self, test):
            super().addSuccess(test)
            passed.append(test.id())

    result = unittest.TextTestRunner(resultclass=Result, failfast=True).run(tests)
    if (not REQUIRED or not result.wasSuccessful() or result.testsRun != len(REQUIRED) or result.skipped
            or result.expectedFailures or sorted(passed) != sorted(REQUIRED)):
        raise RuntimeError('必要測試未全數通過')
    for name in ('woof.store', 'woof.agent.loop', *(key.split('.')[0] for key in CASES)):
        if not Path(sys.modules[name].__file__).resolve().is_relative_to(src):
            raise RuntimeError('載入位置與候選版本不同：' + name)
    print('CACHE_PASS', len(passed))


def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT, timeout=45)


def commit(ref):
    return git('rev-parse', '--verify', '--end-of-options', ref + '^{commit}').decode().strip()


def unpack(oid, package, src):
    expected = {}
    for row in git('ls-tree', '-rz', oid).split(b'\0'):
        if not row:
            continue
        info, path = row.split(b'\t', 1)
        mode, kind, blob = info.decode().split()
        if kind != 'blob' or mode not in ('100644', '100755'):
            raise ValueError('發行內容只接受一般檔案')
        expected[path.decode('utf-8')] = blob
    archive = package or src.parent / 'source.zip'
    if not package:
        git('archive', '--format=zip', '--output=' + str(archive), oid)
    with zipfile.ZipFile(archive) as z:
        files = [item for item in z.infolist() if not item.is_dir()]
        names = [item.filename for item in files]
        if (not expected or set(names) != set(expected) or len(names) != len({n.casefold() for n in names})
                or (package and len(files) != len(z.infolist()))):
            raise ValueError('B 包檔案清單與提交不同')
        for item in files:
            name = item.filename
            path = src / name
            if ('\\' in name or ':' in name or any(p in ('', '.', '..') for p in name.split('/'))
                    or not path.resolve().is_relative_to(src) or (item.external_attr >> 16) & 0o170000 == 0o120000):
                raise ValueError('套件路徑異常')
            buf = z.read(item)
            blob = hashlib.sha1(b'blob %d\0' % len(buf) + buf).hexdigest()
            if blob != expected[name]:
                raise ValueError('檔案內容與提交不同：' + name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(buf)
    if package:
        version = tomllib.loads((src / 'pyproject.toml').read_text(encoding='utf-8'))['project']['version']
        if package.name != f'WOOF-B-app-v{version}.zip':
            raise ValueError('B 包檔名與程式版本不同')
    for name in ('scripts/cache_gate.py', 'tests/cache_prefix_test.py'):
        if not (src / name).is_file() or (src / name).read_bytes() != (ROOT / name).read_bytes():
            raise ValueError('候選版須包含本次發版使用的完整檢查：' + name)


def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def check(ref, package=None):
    oid = commit(ref)
    base = ROOT / 'release' / 'build'
    base.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='check-', dir=base) as tmp:
        src, data = Path(tmp).resolve() / 'src', Path(tmp).resolve() / 'data'
        src.mkdir()
        data.mkdir()
        fingerprint = digest(package) if package else ''
        unpack(oid, package, src)
        env = {k:v for k,v in os.environ.items() if k.upper() in ('SYSTEMROOT', 'WINDIR', 'COMSPEC', 'PATH', 'PATHEXT', 'SYSTEMDRIVE', 'OS', 'NUMBER_OF_PROCESSORS', 'PROCESSOR_ARCHITECTURE')}
        for key in ('WOOF_DATA', 'HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'TMP', 'TEMP', 'TMPDIR'):
            env[key] = str(data)
        env['NO_PROXY'] = '*'
        proc = subprocess.run([sys.executable, '-I', '-B', '-X', 'utf8', str(Path(__file__).resolve()), '--suite'],
                              cwd=src, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
        if proc.returncode or proc.stdout.strip().splitlines()[-1:] != [f'CACHE_PASS {len(REQUIRED)}'.encode()]:
            print(proc.stderr[-2000:].decode('utf-8', 'replace'), file=sys.stderr)
            raise RuntimeError('快取驗收中止：' + oid[:12])
        if package and digest(package) != fingerprint:
            raise ValueError('檢查期間 B 包已變更')
        print(f'快取驗收通過：{oid[:12]}，{len(REQUIRED)} 項', file=sys.stderr, flush=True)
        if package:
            print('WOOF_PACKAGE_OK', oid, fingerprint)


def main():
    if sys.argv[1:] == ['--suite']:
        run_suite()
        return
    ap = argparse.ArgumentParser()
    ap.add_argument('--ref', default='HEAD')
    ap.add_argument('--package', type=Path)
    ap.add_argument('--pre-push', action='store_true')
    args = ap.parse_args()
    if args.pre_push:
        pending = set()
        for line in sys.stdin:
            _, local, remote, _ = line.split()
            if remote == 'refs/heads/main' or remote.startswith('refs/tags/v'):
                if not re.fullmatch('[0-9a-f]{40}', local):
                    raise ValueError('推送提交格式異常')
                if local.strip('0'):
                    pending.add(commit(local))
        for oid in sorted(pending):
            check(oid)
        print('WOOF_PUSH_OK')
    else:
        check(args.ref, args.package)


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        sys.exit('停止發布：' + str(exc))
