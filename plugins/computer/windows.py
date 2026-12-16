"""桌面座標使用實體像素。鍵盤、滑鼠與視窗操作都走 Windows API。"""
import ctypes as C
from ctypes import wintypes as W
from contextlib import contextmanager
import time

from . import _BUTTONS, _ints


class _Mouse(C.Structure):
    _fields_ = [('x', W.LONG), ('y', W.LONG), ('data', W.DWORD), ('flags', W.DWORD),
                ('time', W.DWORD), ('extra', C.c_size_t)]


class _Key(C.Structure):
    _fields_ = [('key', W.WORD), ('scan', W.WORD), ('flags', W.DWORD), ('time', W.DWORD), ('extra', C.c_size_t)]


class _Event(C.Union):
    _fields_ = [('mouse', _Mouse), ('keyboard', _Key)]


class _Input(C.Structure):
    _fields_ = [('kind', W.DWORD), ('event', _Event)]


_USER = C.WinDLL('user32', use_last_error=True)
_ENUM = C.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
_MON = C.WINFUNCTYPE(W.BOOL, W.HANDLE, W.HDC, C.POINTER(W.RECT), W.LPARAM)


def _fn(name, result, *params):
    f = getattr(_USER, name)
    f.argtypes, f.restype = params, result
    return f


_dpi = _fn('SetThreadDpiAwarenessContext', W.HANDLE, W.HANDLE)
_send = _fn('SendInput', W.UINT, W.UINT, C.POINTER(_Input), C.c_int)
_down = _fn('GetAsyncKeyState', C.c_short, C.c_int)
_metric = _fn('GetSystemMetrics', C.c_int, C.c_int)
_enum = _fn('EnumWindows', W.BOOL, _ENUM, W.LPARAM)
_monitors = _fn('EnumDisplayMonitors', W.BOOL, W.HDC, C.c_void_p, _MON, W.LPARAM)
_from_point = _fn('MonitorFromPoint', W.HANDLE, W.POINT, W.DWORD)
_title = _fn('GetWindowTextW', C.c_int, W.HWND, W.LPWSTR, C.c_int)
_visible = _fn('IsWindowVisible', W.BOOL, W.HWND)
_iconic = _fn('IsIconic', W.BOOL, W.HWND)
_foreground = _fn('GetForegroundWindow', W.HWND)
_activate = _fn('SetForegroundWindow', W.BOOL, W.HWND)
_show = _fn('ShowWindowAsync', W.BOOL, W.HWND, C.c_int)
_position = _fn('SetWindowPos', W.BOOL, W.HWND, W.HWND, C.c_int, C.c_int, C.c_int, C.c_int, W.UINT)
_rect = _fn('GetWindowRect', W.BOOL, W.HWND, C.POINTER(W.RECT))
_get_pos = _fn('GetCursorPos', W.BOOL, C.POINTER(W.POINT))
_set_pos = _fn('SetCursorPos', W.BOOL, C.c_int, C.c_int)
_vk = _fn('VkKeyScanW', C.c_short, W.WCHAR)


def _ok(success):
    if not success:
        raise C.WinError(C.get_last_error())


def _emit(*events):
    inputs = (_Input * len(events))(*events)
    _ok(_send(len(inputs), inputs, C.sizeof(_Input)) == len(inputs))


def _mouse(flag, delta=0):
    return _Input(0, _Event(mouse=_Mouse(0, 0, delta, flag)))


def _key(key, up=False):
    extended = key in {33,34,35,36,37,38,39,40,44,45,46,91,92,93,111}
    return _Input(1, _Event(keyboard=_Key(key, 0, int(extended) | (2 if up else 0))))


_KEYS = dict(backspace=8, tab=9, enter=13, shift=16, ctrl=17, control=17, alt=18,
             pause=19, capslock=20, esc=27, escape=27, space=32, pageup=33, pgup=33,
             pagedown=34, pgdn=34, end=35, home=36, left=37, up=38, right=39, down=40,
             printscreen=44, insert=45, delete=46, win=91, windows=91, meta=91, menu=93,
             numlock=144, scrolllock=145, mute=173, volumedown=174, volumeup=175, playpause=179,
             plus=187, minus=189)
_KEYS.update({f'f{i}': 111+i for i in range(1,25)})
_KEYS.update({f'num{i}': 96+i for i in range(10)})


def _keys(chord):
    result = []
    for part in chord.lower().split('+'):
        name = part.strip()
        code = _KEYS.get({'return':'enter', 'del':'delete'}.get(name, name))
        if code is None and len(name) == 1:
            code = _vk(name)
            if code != -1:
                result.extend(v for mask, v in ((256,16),(512,17),(1024,18)) if code & mask)
                code &= 255
        if code is None or code < 1:
            raise ValueError(f'請確認按鍵 {part}')
        result.append(code)
    return list(dict.fromkeys(result))


@contextmanager
def _held(keys):
    sent = []
    try:
        for code in keys:
            _emit(_key(code))
            sent.append(code)
        yield
    finally:
        if sent:
            _emit(*(_key(code, True) for code in reversed(sent)))


def _bounds(r):
    return r.left, r.top, r.right-r.left, r.bottom-r.top


class _Physical:
    def __init__(self, cancel):
        self.cancel = cancel

    def __enter__(self):
        self.previous = _dpi(-4)  # Per Monitor V2，僅限目前工作執行緒
        _ok(self.previous)
        return self

    def __exit__(self, *exc):
        _dpi(self.previous)

    def check(self):
        if self.cancel.is_set() or _down(27) & 0x8000:
            raise InterruptedError('已停止操作')

    def pause(self, ms):
        if type(ms) is not int or ms < 0:
            raise ValueError('毫秒請填非負整數')
        until = time.monotonic() + ms / 1000
        while (left := until-time.monotonic()) > 0:
            self.check()
            self.cancel.wait(min(left, .03))
        self.check()

    def desktop(self):
        return tuple(_metric(i) for i in (76,77,78,79))

    def monitors(self):
        out = {}
        @_MON
        def add(handle, dc, rect, param):
            out[len(out)+1] = _bounds(rect.contents)
            return True
        _ok(_monitors(None, None, add, 0))
        return out

    def capture(self, rect):
        from PIL import ImageGrab
        x, y, w, h = rect
        return ImageGrab.grab((x,y,x+w,y+h), include_layered_windows=True, all_screens=True)

    def cursor(self):
        p = W.POINT()
        _ok(_get_pos(C.byref(p)))
        return p.x, p.y

    def validate(self, hwnd):
        if type(hwnd) is not int or hwnd <= 0 or not _visible(hwnd):
            raise ValueError('請用 info 重新取得視窗編號')

    def rect(self, hwnd):
        r = W.RECT()
        _ok(_rect(hwnd, C.byref(r)))
        return _bounds(r)

    def info(self):
        windows = []
        @_ENUM
        def add(hwnd, param):
            text = C.create_unicode_buffer(512)
            if _visible(hwnd) and _title(hwnd, text, len(text)):
                try:
                    windows.append(dict(hwnd=hwnd, title=text.value, box=self.rect(hwnd), minimized=bool(_iconic(hwnd))))
                except OSError:
                    pass
            return True
        _ok(_enum(add, 0))
        return dict(desktop=self.desktop(), monitors=self.monitors(), cursor=self.cursor(), active=_foreground(), windows=windows)

    def focus(self, hwnd):
        if _iconic(hwnd):
            _show(hwnd, 9)
            self.pause(100)
        if _foreground() != hwnd:
            _activate(hwnd)
            self.pause(100)
        if _foreground() != hwnd:
            raise RuntimeError('請將指定視窗切到前景')

    def window(self, op, hwnd, box):
        if op == 'focus':
            self.focus(hwnd)
        elif op == 'resize':
            _ok(_position(hwnd, None, *box, 0x0014))
        else:
            _ok(_show(hwnd, {'restore':9,'minimize':6,'maximize':3}[op]))
        self.pause(120)

    def type_text(self, text):
        raw = text.encode('utf-16-le')
        for i in range(0, len(raw), 128):
            self.check()
            buf = raw[i:i+128]
            _emit(*(_Input(1, _Event(keyboard=_Key(0, buf[j] + (buf[j+1]<<8), f)))
                    for j in range(0, len(buf), 2) for f in (4,6)))

    def key(self, chord):
        with _held(_keys(chord)):
            pass

    def pointer(self, op, start, end, args):
        if not all(_from_point(W.POINT(*p), 0) for p in (start,end)):
            raise ValueError('請選擇螢幕範圍內的位置')
        down = (2,8,32)[_BUTTONS.index(args.get('button','left'))]
        count = args.get('count',1)
        if type(count) is not int or count < 1:
            raise ValueError('點擊次數請填正整數')
        modifiers = _keys(args['key']) if args.get('key') else []
        if any(k not in (16,17,18,91) for k in modifiers):
            raise ValueError('滑鼠可搭配 Ctrl、Alt、Shift、Win')
        _ok(_set_pos(*start))
        if self.cursor() != start:
            raise RuntimeError('滑鼠無法移到指定位置')
        with _held(modifiers):
            if op == 'click':
                for i in range(count):
                    if i:
                        self.pause(65)
                    _emit(_mouse(down), _mouse(down*2))
            elif op == 'scroll':
                dx, dy = _ints(args['delta'], 2)
                for flag, n in ((0x1000,dx),(0x800,dy)):
                    if n:
                        _emit(_mouse(flag, 120*n))
            elif op == 'drag':
                ms = args.get('ms', 400)
                if type(ms) is not int or ms < 0:
                    raise ValueError('請填拖曳毫秒數')
                steps = max(1, ms//16)
                _emit(_mouse(down))
                try:
                    for i in range(1, steps+1):
                        self.pause(ms//steps)
                        _ok(_set_pos(*(round(a+(b-a)*i/steps) for a,b in zip(start,end))))
                finally:
                    _emit(_mouse(down*2))


class _ThreadInfo(C.Structure):
    _fields_ = [('size', W.DWORD), ('flags', W.DWORD)] + [(name,W.HWND) for name in
               ('active','focus','capture','menu','move','caret')] + [('caretRect',W.RECT)]


_pid = _fn('GetWindowThreadProcessId',W.DWORD,W.HWND,C.POINTER(W.DWORD))
_thread = _fn('GetGUIThreadInfo',W.BOOL,W.DWORD,C.POINTER(_ThreadInfo))
_root = _fn('GetAncestor',W.HWND,W.HWND,W.UINT)
_child = _fn('ChildWindowFromPointEx',W.HWND,W.HWND,W.POINT,W.UINT)
_convert = _fn('ScreenToClient',W.BOOL,W.HWND,C.POINTER(W.POINT))
_client = _fn('GetClientRect',W.BOOL,W.HWND,C.POINTER(W.RECT))
_enabled = _fn('IsWindowEnabled',W.BOOL,W.HWND)
_post = _fn('PostMessageW',W.BOOL,W.HWND,W.UINT,W.WPARAM,W.LPARAM)
_scan = _fn('MapVirtualKeyW',W.UINT,W.UINT,W.UINT)
_at = _fn('WindowFromPoint',W.HWND,W.POINT)
_last = _fn('GetLastInputInfo',W.BOOL,C.POINTER(W.DWORD))
_tick = C.WinDLL('kernel32').GetTickCount
_tick.restype = W.DWORD
_frame = C.WinDLL('dwmapi').DwmGetWindowAttribute
_frame.argtypes = [W.HWND,W.DWORD,C.POINTER(W.RECT),W.DWORD]
_frame.restype = C.c_long


def _identity(hwnd):
    pid = W.DWORD()
    tid = _pid(hwnd, C.byref(pid))
    _ok(tid)
    return pid.value, tid


def _client_point(hwnd, point, inside=True):
    p, r = W.POINT(*point), W.RECT()
    _ok(_convert(hwnd,C.byref(p)))
    _ok(_client(hwnd,C.byref(r)))
    if inside and not (0<=p.x<r.right and 0<=p.y<r.bottom):
        raise ValueError('請指定視窗內容區內的座標')
    return p.x,p.y


def _packed(x,y):
    if min(x,y)<-32768 or max(x,y)>32767:
        raise ValueError('超過 Windows 訊息座標範圍')
    return (x & 65535) | ((y & 65535)<<16)


def _mouse_target(hwnd,point):
    dst=hwnd
    for _ in range(32):
        pt=_client_point(dst,point)
        sub=_child(dst,W.POINT(*pt),7)
        if not sub or sub==dst:
            return dst,pt
        dst=sub
    raise RuntimeError('請重新取得視窗內容')


def _keyboard_target(hwnd):
    state=_ThreadInfo(C.sizeof(_ThreadInfo))
    _ok(_thread(_identity(hwnd)[1],C.byref(state)))
    if state.focus and _root(state.focus,2)==hwnd:
        return state.focus
    return hwnd


def _last_event():
    data=(W.DWORD*2)(8,0)
    _ok(_last(data))
    return data[1]


class Windows(_Physical):
    """視窗訊息走指定 HWND，實體鍵鼠由 Windows 類別單獨處理。"""
    native = None
    activity = True
    guard = None
    def __exit__(self,*exc):
        try:
            if self.native:
                self.native.close()
        finally:
            super().__exit__(*exc)

    def check(self):
        super().check()
        if self.guard:
            self.guard()

    def info(self):
        result=super().info()
        for row in result['windows']:
            try:
                row['pid']=_identity(row['hwnd'])[0]
            except OSError:
                continue
        return result

    def identity(self,h):
        self.validate(h)
        if _root(h,2)!=h:
            raise ValueError('請指定 info 列出的主視窗或對話框')
        return (*_identity(h),*self.rect(h))

    def available(self,h):
        if _iconic(h):
            raise RuntimeError('視窗已最小化，請先還原')
        if not _enabled(h):
            raise RuntimeError('視窗正在等候對話框，請用 info 查看')

    def active(self,h):
        return _foreground()==h

    def recent(self,h=None):
        if not self.activity:
            return False
        if h and not self.active(h) and _root(_at(W.POINT(*self.cursor())),2)!=h:
            return False
        return ((_tick()-_last_event()) & 0xffffffff)<600

    def input_tick(self):
        return _last_event() if self.activity else None

    def check_input(self,previous):
        if previous is None:
            self.quiet()
        elif self.activity and previous!=_last_event():
            raise InterruptedError('等待期間有其他鍵鼠輸入，請重新確認進度')

    def quiet(self,h=None):
        if self.recent(h):
            raise InterruptedError('使用者正在操作，已暫停；請重新確認視窗狀態')

    def on_target(self,h,point):
        return _root(_at(W.POINT(*point)),2)==h

    def request(self,op,h,timeout=6,**params):
        from .native import Native
        identity=self.identity(h)
        if not self.native:
            self.native=Native(self.check)
        if identity!=self.identity(h):
            raise RuntimeError('等待視窗助手時目標已改變，請重新觀察')
        return self.native.call(op,hwnd=h,pid=identity[0],activity=self.activity,timeout=timeout,**params)

    def capture_window(self,h):
        self.validate(h)
        if _iconic(h):
            raise RuntimeError('此視窗已最小化，請還原後截圖')
        before=self.identity(h)
        image=self.request('capture',h)
        if before!=self.identity(h):
            raise RuntimeError('截圖時視窗已移動，請重新截圖')
        r=W.RECT()
        rect=before[2:]
        if _frame(h,9,C.byref(r),C.sizeof(r))==0 and _bounds(r)[2:]==image.size:
            rect=_bounds(r)
        if rect[2:]!=image.size:
            raise RuntimeError('視窗與截圖尺寸不符，請重新觀察')
        return image,rect

    def background(self,h,op,a,start=None,end=None):
        self.check()
        self.available(h)
        self.quiet(h)
        identity=self.identity(h)
        def send(msg,w,l,release=False):
            if not release:
                self.check()
                self.quiet(h)
                self.available(h)
                if self.identity(h)!=identity:
                    raise RuntimeError('視窗位置已改變，請重新觀察')
            if _root(dst,2)!=h or _identity(dst)!=owner:
                raise RuntimeError('輸入目標已改變')
            _ok(_post(dst,msg,w,l))
        if op in ('type','key'):
            dst=_keyboard_target(h)
            owner=_identity(dst)
            if op=='type':
                raw=a['text'].encode('utf-16-le')
                for i in range(0,len(raw),2):
                    send(0x102,raw[i] | (raw[i+1]<<8),1)
                return
            held=[]
            try:
                for vk in _keys(a['key']):
                    flags=1 | (_scan(vk,0)<<16) | ((vk in (33,34,35,36,37,38,39,40,45,46,91,92))<<24)
                    send(0x100,vk,flags)
                    held.append((vk,flags))
            finally:
                for vk,flags in reversed(held):
                    send(0x101,vk,flags | 0xc0000000,True)
            return
        dst,pt=_mouse_target(h,start)
        owner=_identity(dst)
        flags=0
        for vk in (_keys(a['key']) if a.get('key') else []):
            if vk not in (16,17):
                raise ValueError('背景滑鼠可搭配 Shift、Ctrl')
            flags |= 4 if vk==16 else 8
        loc=_packed(*pt)
        if op=='move':
            send(0x200,flags,loc)
        elif op=='scroll':
            for msg,n in zip((0x20e,0x20a),_ints(a['delta'],2)):
                if n:
                    send(msg,_packed(flags,n*120),_packed(*start))
        else:
            down,mask={'left':(0x201,1),'right':(0x204,2),'middle':(0x207,16)}[a.get('button','left')]
            count=a.get('count',1) if op=='click' else 1
            if type(count)!=int or count<1:
                raise ValueError('請確認點擊次數')
            ms=a.get('ms',400)
            if op=='drag':
                _client_point(h,end)
                last=_client_point(dst,end,False)
                if type(ms)!=int or ms<0:
                    raise ValueError('請填拖曳毫秒數')
            for i in range(count):
                if i: self.pause(60)
                send(down+2 if i%2 else down,flags|mask,loc)
                try:
                    if op=='drag':
                        steps=max(1,ms//16)
                        for j in range(1,steps+1):
                            self.pause(ms//steps)
                            loc=_packed(*(round(x+(y-x)*j/steps) for x,y in zip(pt,last)))
                            send(0x200,flags|mask,loc)
                finally:
                    send(down+1,flags,loc,True)
