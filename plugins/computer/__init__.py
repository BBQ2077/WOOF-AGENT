"""指定視窗優先在背景操作，同一批依序執行，遇到未確認狀態就交回模型。"""
import asyncio
import json
import threading
import time

from woof.agent import desktop
from .pictures import shot, validate_view, stamp, forget

_POINTER = {'move','click','drag','scroll'}
_INPUT = _POINTER | {'key','type'}
_WINDOW = {'focus','restore','minimize','maximize','resize'}
_CONTROL = {'invoke','set_value','select','toggle','expand','collapse'}
_ACTIONS = 'info screenshot move click drag scroll key type focus minimize maximize restore resize wait controls read invoke set_value select toggle expand collapse wait_for verify'.split()
_BUTTONS = ['left', 'right', 'middle']


def _array(size):
    return {'type': 'array', 'items': {'type': 'integer'}, 'minItems': size, 'maxItems': size}


_SCHEMA = {'type': 'object', 'properties': {
    'hwnd': {'type':'integer','description':'整批預設視窗，背景輸入請指定'},
    'snapshot': {'type':'string','description':'上次觀察的視窗版本，搭配 view 帶回'},
    'foreground': {'type':'boolean','description':'需使用實體鍵鼠時才請求，先確認前次效果'},
    'independent': {'type':'boolean','description':'與其他視窗無相依，允許背景並行'},
    'view': {**_array(6), 'description': '照上次同一視窗截圖點選時原樣帶回，省略用桌面實際像素'},
    'actions': {'type': 'array', 'items': {'type': 'object', 'properties': {
        'action': {'type': 'string', 'enum': _ACTIONS},
        'name': {'type':'string','description':'元件名稱，精確比對'},
        'aid': {'type':'string','description':'AutomationId'},
        'element': {'type':'string','description':'controls 取得的元件識別碼'},
        'limit': {'type':'integer','description':'列出元件數，預設 40、最多 150'},
        'window': {'type':'string','description':'wait_for/verify 視窗標題包含的文字；唯一符合後成為接下來的預設視窗'},
        'state': {'type':'string','enum':['exists','absent','enabled','selected','checked','unchecked','value']},
        'full': {'type':'boolean','description':'截圖送出完整指定範圍，包含相同畫面'},
        'at': {**_array(2), 'description': '滑鼠位置 [x,y]'},
        'to': {**_array(2), 'description': '拖曳終點'},
        'button': {'type': 'string', 'enum': _BUTTONS},
        'count': {'type': 'integer', 'description': '點擊次數'},
        'delta': {**_array(2), 'description': '滾動格數 [向右,向上]，向左或下用負值'},
        'key': {'type': 'string', 'description': '例如 Ctrl+Shift+S；搭配滑鼠時按住修飾鍵'},
        'text': {'type': 'string'}, 'ms': {'type': 'integer', 'description': '拖曳、等待或 wait_for 上限毫秒'},
        'hwnd': {'type': 'integer', 'description': 'info 的視窗編號'},
        'monitor': {'type': 'integer', 'description': '截圖螢幕編號，省略為全桌面'},
        'box': {**_array(4), 'description': '截圖或調整視窗 [桌面左,上,寬,高]，副螢幕可為負座標'},
    }, 'required': ['action']}}}, 'required': ['actions']}


def _ints(values, length):
    if not isinstance(values, (list, tuple)) or len(values) != length or any(
            type(n) is not int or abs(n) > 2**30 for n in values):
        raise ValueError(f'請給 {length} 個整數')
    return tuple(values)


def _point(pair, view):
    x, y = _ints(pair, 2)
    if view is None:
        return x, y
    left, top, w, h, sw, sh = _ints(view, 6)
    if min(w, h, sw, sh) <= 0 or not (0 <= x < sw and 0 <= y < sh):
        raise ValueError('請使用截圖範圍內的座標')
    return left + (2*x+1)*w//(2*sw), top + (2*y+1)*h//(2*sh)


def _box(value):
    x, y, w, h = _ints(value, 4)
    if w < 1 or h < 1:
        raise ValueError('寬高請填正整數')
    return x, y, w, h


def _crop(rect, desktop):
    x, y, w, h = _box(rect)
    l, t, dw, dh = desktop
    right, bottom = min(l+dw, x+w), min(t+dh, y+h)
    x, y = max(l, x), max(t, y)
    return _box([x, y, right-x, bottom-y])


def _selector(a):
    return {k:a[k] for k in ('name','aid','element') if a.get(k)}


def _observe(win,h,a,wait):
    state=a.get('state','exists')
    selector=_selector(a)
    title=a.get('window')
    ms=a.get('ms',4000) if wait else 0
    if type(ms)!=int or not 0<=ms<=120000:
        raise ValueError('條件等待請填 0 到 120000 毫秒')
    if state=='value' and not isinstance(a.get('text'),str):
        raise ValueError('比對欄位值請填 text')
    if title and (selector or state not in ('exists','absent')):
        raise ValueError('先等候視窗，再指定元件')
    if not title and (not h or not selector):
        raise ValueError('請指定 window 或視窗內的元件')
    until=time.monotonic()+ms/1000
    while True:
        win.check()
        if title:
            rows=[r for r in win.info()['windows'] if title.casefold() in r['title'].casefold()]
            if len(rows)>1 and state!='absent':
                raise RuntimeError('有多個符合標題的視窗，請用 info 指定 hwnd')
            row=rows[0] if rows else None
        else:
            row=win.request('read',h,**selector,text=a.get('text'),
                            timeout=max(.15,min(6,until-time.monotonic())) if ms else 6)
        values=row or {}
        if {'exists':row is not None, 'absent':row is None, 'enabled':values.get('enabled'),
            'selected':values.get('selected'), 'checked':values.get('toggle')=='On',
            'unchecked':values.get('toggle')=='Off', 'value':values.get('matches')}[state]:
            return row
        left=until-time.monotonic()
        if left<=0:
            raise RuntimeError(f'條件 {state} 尚未成立。目前狀態：{json.dumps(row,ensure_ascii=False)}')
        win.pause(max(1,min(100,int(left*1000))))


def _control(win,h,op,a):
    selector=_selector(a)
    if op=='controls':
        return win.request(op,h,limit=max(1,min(150,int(a.get('limit',40)))),**selector)
    if not selector:
        raise ValueError('請指定 name、aid 或 element')
    if op=='read':
        row=win.request(op,h,**selector)
        if row is None:
            raise RuntimeError('找不到指定元件')
        return row
    win.available(h)
    win.quiet(h)
    if op=='set_value' and not isinstance(a.get('text'),str):
        raise ValueError('請填 text')
    sent=win.request(op,h,**selector,text=a.get('text'))
    if op in ('set_value','select'):
        test={**a,**sent,'state':'value' if op=='set_value' else 'selected','ms':a.get('ms',1500)}
        return {'狀態':'已驗證','結果':_observe(win,h,test,True)}
    return {'狀態':'已送出',**sent}


def _input(win,h,op,a,view,physical):
    start=end=None
    if op in _POINTER:
        if a.get('at') is not None:
            start=_point(a['at'],view)
        elif op=='move' or not physical:
            raise ValueError('請指定 at 座標')
        else:
            start=win.cursor()
        end=_point(a['to'],view) if op=='drag' else start
    if not physical:
        if not h:
            raise ValueError('請先用 info 取得目標 hwnd')
        win.background(h,op,a,start,end)
        return
    if h:
        win.available(h)
        win.focus(h)
        if op in _POINTER and not win.on_target(h,start):
            raise RuntimeError('指定位置屬於另一個視窗，請重新截圖')
        win.guard=lambda: _check_focus(win,h)
    try:
        win.check()
        if op=='key':
            win.key(a['key'])
        elif op=='type':
            win.type_text(a['text'])
        else:
            win.pointer(op,start,end,a)
    finally:
        win.guard=None


def _check_focus(win,h):
    if not win.active(h):
        raise InterruptedError('作用中的視窗已改變，請確認進度')


def _perform(win,args,sid,settings=None):
    # 只有送到模型的畫面才適合拿來做下一次的差異圖。
    try:
        return _batch(win,args,sid,settings)
    except BaseException:
        forget(sid)
        raise


def _batch(win,args,sid,settings):
    out,images=[],[]
    actions=args.get('actions')
    if not isinstance(actions,list) or not actions:
        raise ValueError('請列出要執行的 actions')
    physical=settings is None or settings['physical']
    settings=settings or {}
    default=args.get('hwnd')
    win.activity=settings.get('activity',True)
    seen={}
    previous_input=None
    for index,a in enumerate(actions,1):
        win.check()
        op=a['action']
        h=a.get('hwnd',default)
        if op in ('wait','info') or (op in ('wait_for','verify') and a.get('window')):
            h=None
        try:
            if h is not None:
                if type(h) is not int or h<=0:
                    raise ValueError('請用 info 取得正確的 hwnd')
                win.validate(h)
                current=win.identity(h)
                if seen.setdefault(h,current)!=current:
                    raise RuntimeError('視窗位置、大小或身分已改變，請重新觀察')
                if args.get('snapshot') and h==args.get('hwnd',h):
                    validate_view(win,h,sid,None,args['snapshot'])
            if op in ('click','type') and _selector(a):
                if not settings.get('controls',True):
                    raise ValueError('請直接指定 invoke 或 set_value 操作元件')
                op='invoke' if op=='click' else 'set_value'
            row={'步驟':index,'動作':op}
            if h: row['hwnd']=h
            if op=='info':
                row.update(win.info())
            elif op=='screenshot':
                note,pic=shot(win,h,a,sid,settings.get('optimize',True))
                row.update(note)
                if pic:
                    images.append(pic)
                    row['圖片']=len(images)
            elif op in ('wait_for','verify'):
                observed=_observe(win,h,a,op=='wait_for')
                if a.get('window') and observed:
                    if settings.get('approved') and observed['hwnd']!=default:
                        raise RuntimeError('對話框已出現，請重新指定前景操作的目標')
                    default=observed['hwnd']
                    seen[default]=win.identity(default)
                row.update({'狀態':'已驗證','結果':observed})
            elif op in _CONTROL or op in ('read','controls'):
                if not h:
                    raise ValueError('請指定 hwnd')
                row.update(_control(win,h,op,a))
                row['snapshot']=stamp(win,h,sid)
            elif op=='wait':
                win.pause(a.get('ms',300))
                continue
            elif op in _INPUT or op in _WINDOW:
                if op in _POINTER:
                    validate_view(win,h,sid,args.get('view'),args.get('snapshot'))
                if physical:
                    win.check_input(previous_input)
                if op in _INPUT:
                    _input(win,h,op,a,args.get('view'),physical)
                else:
                    if not h or not physical:
                        raise ValueError('管理視窗請指定 hwnd 並使用前景操作')
                    win.window(op,h,_box(a['box']) if op=='resize' else None)
                    seen.pop(h,None)
                if physical:
                    previous_input=win.input_tick()
                row.update({'狀態':'已送出','方式':'前景' if physical else '背景'})
            else:
                raise ValueError('請確認 action 名稱')
            out.append(row)
        except Exception as e:
            detail='\n'.join(json.dumps(r,ensure_ascii=False) for r in out[-4:])
            raise RuntimeError(f'第 {index} 步 {op} 停下：{e}。後續步驟尚未執行，請先確認目前狀態。\n{detail}') from e
    return {'output':f'已執行 {len(actions)} 步'+''.join('\n'+json.dumps(r,ensure_ascii=False) for r in out),'images':images}


def _run(args,sid,cancel):
    from .windows import Windows
    settings=args['_settings']
    h=None if settings['physical'] else desktop.target(args)
    with desktop.reserve(h,cancel), Windows(cancel) as win:
        if not settings.get('active',lambda:True)():
            raise InterruptedError('設定已更新，請重新確認操作')
        if settings.get('approved') and settings.get('activity',True):
            win.pause(650)
        return _perform(win,args,sid,settings)


async def computer_use(args,ctx,settings=None):
    from woof.agent import tasks,loop
    config=dict(settings or {})
    mode=config.get('mode','優先背景')
    actions=args.get('actions')
    if not isinstance(actions,list) or not actions or not all(isinstance(a,dict) for a in actions):
        raise ValueError('請列出要執行的 actions')
    if any(a.get('action') not in _ACTIONS for a in actions):
        raise ValueError('請確認 actions 內的動作名稱')
    # 前景確認在第一步之前完成，背景送過的動作不會重播。
    need=args.get('foreground') is True or any(a['action'] in _WINDOW or (
        a['action'] in _POINTER and any(k.strip().lower() in ('alt','win','meta','windows')
            for k in str(a.get('key','')).split('+'))) for a in actions)
    config['physical']=mode=='前景操作'
    if need and not config['physical']:
        if mode!='優先背景':
            return {'is_error':True,'output':'目前僅限背景，請改用指定視窗的背景操作。'}
        if any(a.get('action') in _INPUT|_WINDOW and not a.get('hwnd',args.get('hwnd')) for a in actions):
            return {'is_error':True,'output':'請用 info 先選擇要切到前景的 hwnd。'}
        turn=ctx.turn
        if (turn.session.get('engine_state') or {}).get('headless'):
            return {'is_error':True,'output':'這批操作需要使用者確認前景操作。'}
        label='允許這一批使用前景'
        summary='、'.join(f"{a.get('action')}（{a.get('hwnd',args.get('hwnd'))}）" for a in actions if a.get('action') in _INPUT|_WINDOW)
        reply=await tasks.ask(turn,'這批操作會切換視窗或使用你的滑鼠鍵盤。允許嗎？\n'+summary,[label,'保持背景'])
        if reply!=label:
            return {'is_error':True,'output':'已保持背景，這批操作尚未執行。'}
        config.update(physical=True,approved=True)
    active=config.get('active',lambda:True)
    if not active() or loop._user_steer_waiting(ctx.session_id):
        return {'is_error':True,'output':'已收到插話或設定更新，這一批尚未執行。'}
    cancel=threading.Event()
    work=asyncio.create_task(asyncio.to_thread(_run,{**args,'_settings':config},ctx.session_id,cancel))
    try:
        while not work.done():
            await asyncio.wait([work],timeout=.08)
            if not active() or loop._user_steer_waiting(ctx.session_id):
                cancel.set()
        return work.result()
    finally:
        cancel.set()
        if not work.done():
            await asyncio.gather(work,return_exceptions=True)


def register(woof):
    async def run(args,ctx):
        # 設定重載後，已在排隊或等待使用者回答的批次交回模型重新確認。
        from woof.loader import REG
        owner=REG.tools.get('computer_use')
        def active():
            return REG.tools.get('computer_use') is owner
        return await computer_use(args,ctx,{**woof.settings,'active':active})
    woof.add_tool('computer_use','操作 Windows。info 看視窗；指定 hwnd 在背景用 controls 找元件，read 讀取，invoke 點按，set_value 設值；或 screenshot 後帶 view、snapshot 點選。actions 依序執行，已送出不等於完成，用 wait_for 等條件、verify 檢查或截圖確認。需要實體鍵鼠時指定 foreground。',_SCHEMA,run)
