#!/usr/bin/python3
"""A mouse-accessible reference tab for this kitty window."""
import curses
import json
import locale
import os
from wcwidth import wcwidth

SECTIONS = ('终端与分屏', '工作台', '全部映射')
COMMON = (
    ('Ctrl+Shift+F1', '打开快捷键页'),
    ('Ctrl+Shift+F2', '打开窗格管理'),
    ('Ctrl+Shift+Alt+V', '左右分屏，继承当前终端'),
    ('Ctrl+Shift+Alt+H', '上下分屏，继承当前终端'),
    ('Ctrl+Shift+Enter', '按可用空间自动分屏'),
    ('Ctrl+Shift+] / [', '聚焦下一个 / 上一个窗格'),
    ('Ctrl+Shift+T', '新建标签'),
    ('Ctrl+Shift+→ / ←', '切换到下一个 / 上一个标签'),
    ('Ctrl+Shift+N', '新建带工作台的窗口'),
    ('Ctrl+Shift+W', '关闭当前窗格'),
    ('Ctrl+Shift+C / V', '复制选区 / 粘贴'),
    ('Ctrl+Shift+/', '搜索终端回滚记录'),
    ('Ctrl+Shift++ / −', '增大 / 减小字体'),
    ('Shift', '智能拼音切换中英文'),
)
HUB = (
    ('Ctrl+Alt+K', '打开或返回常驻工作台'),
    ('1 … 6', 'SSH、技能、软件、服务、SFTP、远程桌面'),
    ('Tab / Shift+Tab', '下一页 / 上一页'),
    ('↑ / ↓', '选择条目'),
    ('Enter', '打开所选连接或操作'),
    ('/', '筛选当前列表'),
    ('N / D', '新建 / 删除选中条目'),
    ('I / M', '查看详情 / 编辑备注'),
    ('C / 空格', '切换范围 / 收藏'),
    ('A', 'SSH、SFTP 或远程桌面快速连接'),
    ('Q', '工作台切回终端'),
    ('Esc', '取消编辑或返回列表'),
)
TRANSLATE = {
    'copy_to_clipboard':'复制到剪贴板', 'paste_from_clipboard':'从剪贴板粘贴',
    'new_tab':'新建标签', 'close_tab':'关闭标签', 'next_tab':'下个标签',
    'previous_tab':'上个标签', 'close_window':'关闭窗格', 'next_window':'下个窗格',
    'previous_window':'上个窗格', 'show_scrollback':'查看回滚记录', 'search_scrollback':'搜索回滚记录',
    'start_resizing_window':'调整窗格尺寸', 'focus_visible_window':'选择窗格', 'swap_with_window':'交换窗格',
}


def description(action):
    if 'pane_action.py ' in action:
        return {'vsplit':'左右分屏','hsplit':'上下分屏','split':'自动分屏','menu':'窗格管理','help':'快捷键'}.get(action.split()[-1], action)
    if 'resident.py' in action and action.startswith('kitten '):
        return '新建带工作台的窗口'
    if '--var=hub_resident=1' in action:
        return '返回常驻工作台'
    if '--var=hub_shell=1' in action:
        return '返回终端标签'
    return TRANSLATE.get(action, action)


def pretty_key(key):
    labels = {'ctrl':'Ctrl','shift':'Shift','alt':'Alt','super':'Super','hyper':'Hyper','meta':'Meta',
              'page_up':'PgUp','page_down':'PgDn','enter':'Enter','right':'→','left':'←','up':'↑','down':'↓'}
    def part(key):
        return labels.get(key, key.upper() if len(key)==1 or key.startswith('f') and key[1:].isdigit() else key)
    return ' → '.join('+'.join(part(k) for k in chord.split('+')) for chord in key.split(' → '))


def width(txt):
    return sum(max(0,wcwidth(c)) for c in str(txt))


def clipped(txt, limit):
    txt=''.join(c if c.isprintable() else ' ' for c in txt)
    if width(txt) <= limit:
        return txt
    out, used=[],0
    for c in txt:
        n=max(0,wcwidth(c))
        if used+n >= limit:
            break
        out.append(c)
        used+=n
    return ''.join(out)+'…' if limit>0 else ''


def show(screen, mappings):
    curses.curs_set(0)
    curses.mousemask(curses.ALL_MOUSE_EVENTS)
    curses.mouseinterval(0)
    screen.keypad(True)
    if curses.has_colors():
        curses.start_color()
        curses.use_default_colors()
        for i,f,b in ((1,6,-1),(2,0,6),(3,7,-1),(4,3,-1)):
            curses.init_pair(i,f,b)
    sections=(COMMON,HUB,tuple(sorted(((pretty_key(k),description(a)+(('  ·  '+c) if c else '')) for k,a,c in mappings), key=lambda row:row[0])))
    page=top=0
    query=''
    editing=False
    while True:
        height,cols=screen.getmaxyx()
        hits=[]
        def put(y,x,txt,color=3,bold=False,limit=None):
            n=min(max(0,cols-x-1),limit if limit is not None else cols)
            s=clipped(txt,n)
            if 0<=y<height and n>0:
                try:screen.addstr(y,x,s,(curses.color_pair(color) if curses.has_colors() else 0)|(curses.A_BOLD if bold else 0))
                except curses.error:pass
            return x+width(s)
        def button(y,x,label,value,active=False):
            if x+width(label)>=cols:
                return x
            end=put(y,x,label,2 if active else 1,True)
            hits.append((y,x,end,value))
            return end+1
        screen.erase()
        put(0,1,'快捷键',1,True)
        x=1
        for i,label in enumerate(SECTIONS):
            x=button(2,x,(' '+label+' ') if cols>=47 else label,'page'+str(i),i==page)
        x=button(3,1,'筛选 /','search')
        if query or editing:
            x=button(3,x,'清除','clear')
            put(3,x,query+'▏' if editing else query,4)
        if page==0:
            put(4,1,'本地继承目录和已导出的变量。普通 SSH 会在同一主机新开登录会话。',3)
        elif page==1:
            put(4,1,'以下按键在常驻工作台内生效。',3)
        else:
            put(4,1,'当前窗口生效的 kitty 按键映射',3)
        rows=[(k,v) for k,v in sections[page] if not query or query.casefold() in (k+' '+v).casefold()]
        size=max(1,height-7)
        top=min(max(0,top),max(0,len(rows)-size))
        split=max(12,min(30,cols//2))
        for i,(key,desc) in enumerate(rows[top:top+size]):
            put(5+i,1,key,1,True,split-2)
            put(5+i,split,desc)
        if not rows: put(5,1,'没有匹配的快捷键',4)
        y=height-1
        x=button(y,1,'▲ 上页','up')
        x=button(y,x,'▼ 下页','down')
        x=button(y,x,'关闭此页','close')
        if cols>=45:
            put(y,x,f'{top+1 if rows else 0}–{min(len(rows),top+size)} / {len(rows)}',3)
        screen.refresh()
        try:k=screen.get_wch()
        except curses.error:continue
        if k==curses.KEY_MOUSE:
            try:_,mx,my,_,ev=curses.getmouse()
            except curses.error:continue
            if ev & curses.BUTTON4_PRESSED:top-=3;continue
            if ev & getattr(curses,'BUTTON5_PRESSED',0):top+=3;continue
            if not ev & (curses.BUTTON1_PRESSED|curses.BUTTON1_CLICKED):continue
            choice=next((v for yy,a,b,v in hits if yy==my and a<=mx<b),'')
            if choice=='close':return
            if choice.startswith('page'):page=int(choice[-1]);top=0;query='';editing=False
            elif choice=='up':top-=size
            elif choice=='down':top+=size
            elif choice=='search':editing=True
            elif choice=='clear':query='';editing=False;top=0
        elif editing:
            if k in ('\n','\r',curses.KEY_ENTER):editing=False
            elif k=='\x1b':query='';editing=False;top=0
            elif k in (curses.KEY_BACKSPACE,'\x7f','\b'):query=query[:-1];top=0
            elif isinstance(k,str) and k.isprintable() and len(query)<128:query+=k;top=0
        elif k in ('q','Q','\x1b'):return
        elif k=='/':editing=True
        elif k in ('1','2','3','\t',curses.KEY_BTAB,curses.KEY_RIGHT,curses.KEY_LEFT):
            page=int(k)-1 if isinstance(k,str) and k in ('1','2','3') else (page+(-1 if k in (curses.KEY_LEFT,curses.KEY_BTAB) else 1))%3
            top=0;query=''
        elif k in (curses.KEY_UP,'k'):top-=1
        elif k in (curses.KEY_DOWN,'j'):top+=1
        elif k==curses.KEY_PPAGE:top-=size
        elif k==curses.KEY_NPAGE:top+=size
        elif k==curses.KEY_HOME:top=0
        elif k==curses.KEY_END:top=len(rows)

if __name__=='__main__':
    locale.setlocale(locale.LC_ALL,'')
    curses.wrapper(show, json.loads(os.environ.pop('HUB_PANE_KEYMAP','[]')))
