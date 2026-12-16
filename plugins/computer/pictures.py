"""用對話、視窗和實際截圖範圍配對；只裁切這次的圖片。"""
from collections import OrderedDict
import hashlib
import threading
from PIL import ImageChops
from woof.agent.loop import save_tool_picture

_lock = threading.Lock()
_recent = OrderedDict()
_views = OrderedDict()


def forget(sid):
    with _lock:
        for cache in (_recent,_views):
            for key in list(cache):
                if key[0]==sid:
                    del cache[key]


def stamp(win,h,sid):
    identity=win.identity(h) if h else win.desktop()
    return hashlib.sha256(repr((sid,h,identity)).encode()).hexdigest()[:16]


def validate_view(win,h,sid,view,expected):
    if not view and not expected:
        return
    with _lock:
        known=_views.get((sid,h,tuple(view))) if view else None
    if (known or expected) and stamp(win,h,sid)!=(expected or known):
        raise RuntimeError('視窗或桌面配置已變，請重新截圖')
    if h and view and (not known or (expected and expected!=known)):
        raise RuntimeError('請先取得這個視窗的截圖和 view')


def shot(win,h,a,sid,optimize):
    from . import _crop
    token=stamp(win,h,sid)
    if h:
        if a.get('monitor') is not None:
            raise ValueError('請選擇視窗或螢幕')
        im,rect=win.capture_window(h)
        if a.get('box') is not None:
            x,y,w,height=_crop(a['box'],rect)
            l,t=x-rect[0],y-rect[1]
            im=im.crop((l,t,l+w,t+height))
            rect=x,y,w,height
    else:
        if a.get('box') is not None and a.get('monitor') is not None:
            raise ValueError('請選擇區域或螢幕')
        desktop=win.desktop()
        rect=win.monitors()[a['monitor']] if a.get('monitor') is not None else a.get('box') or desktop
        rect=_crop(rect,desktop)
        im=win.capture(rect)
    if token!=stamp(win,h,sid):
        raise RuntimeError('視窗或桌面配置改變，請重新截圖')
    note={'snapshot':token,'hwnd':h,'範圍':'完整'}
    key=sid,token,tuple(rect)
    if optimize and im.width*im.height<=8000000:
        with _lock:
            old=_recent.pop(key,None)
            _recent[key]=im
            while len(_recent)>8 or sum(i.width*i.height for i in _recent.values())>12000000:
                _recent.popitem(last=False)
        if old is not None and not a.get('full') and old.mode==im.mode:
            diff=ImageChops.difference(im,old).getbbox(alpha_only=False)
            if diff is None:
                return {**note,'範圍':'畫面相同，沿用上次截圖'},None
            l,t,r,b=diff
            l,t,r,b=max(l-64,0),max(t-64,0),min(r+64,im.width),min(b+64,im.height)
            if (r-l)*(b-t)<im.width*im.height*.6:
                im=im.crop((l,t,r,b))
                rect=(rect[0]+l,rect[1]+t,r-l,b-t)
                note['範圍']='變動區域'
    pic=save_tool_picture(im,sid)
    view=(*rect,*pic['size'])
    with _lock:
        _views[(sid,h,view)]=token
        if len(_views)>512:
            _views.popitem(last=False)
    return {**note,'view':view},pic
