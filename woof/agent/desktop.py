"""只有明確指定單一視窗的獨立操作可以並行。前景與跨視窗操作獨占桌面。"""
from contextlib import contextmanager
import threading

_condition = threading.Condition()
_busy = set()
_queue = []


def target(args):
    acts = args.get('actions')
    if not isinstance(acts,list) or not acts or args.get('foreground'):
        return None
    ids = set()
    for a in acts:
        if not isinstance(a,dict) or a.get('action') not in ('controls','read','invoke','toggle','select',
                'expand','collapse','set_value','screenshot','click','drag','scroll','move','key','type','wait_for','verify','wait'):
            return None
        if a.get('action')=='wait':
            continue
        if a.get('window'):
            return None
        h=a.get('hwnd',args.get('hwnd'))
        if type(h)!=int or h<=0:
            return None
        ids.add(h)
    return next(iter(ids)) if len(ids)==1 else None


def parallel_target(args):
    h=target(args)
    if h and (args.get('independent') is True or all(a['action'] in ('screenshot','controls','read') for a in args['actions'])):
        return h
    return None


@contextmanager
def reserve(h,cancel):
    ticket=(object(),h)
    with _condition:
        _queue.append(ticket)
        try:
            while True:
                if cancel.is_set():
                    raise InterruptedError('已停止操作')
                ahead=_queue[:_queue.index(ticket)]
                if not ((h is None and _busy) or None in _busy or h in _busy or
                        any(h is None or other in (None,h) for _,other in ahead)):
                    _busy.add(h)
                    break
                _condition.wait(.05)
        finally:
            _queue.remove(ticket)
            _condition.notify_all()
    try:
        yield
    finally:
        with _condition:
            _busy.remove(h)
            _condition.notify_all()
