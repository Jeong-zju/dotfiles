#!/usr/bin/python3
"""Run a selected action inside its own terminal tab."""
import os
from pathlib import Path
import subprocess
import sys
import sources
import ssh_login
from catalog import state_dir


def main():
    mode, *arguments = sys.argv[1:]
    # Child tabs use the normal desktop/session environment for user services.
    rt=Path('/run/user')/str(os.getuid())
    if rt.is_dir():
        os.environ.setdefault('XDG_RUNTIME_DIR',str(rt))
        if (rt/'bus').is_socket():
            os.environ.setdefault('DBUS_SESSION_BUS_ADDRESS','unix:path='+str(rt/'bus'))
    hold=mode=='hold'
    try:
        if mode=='ssh':
            host=sources.Host(arguments[0],int(arguments[1]) if len(arguments)>1 else None)
            rc=ssh_login.connect(host)
            if rc>=0 and rc!=255: sources.remember(host)
            hold=rc==255
        else:
            rc=subprocess.run(arguments).returncode
            hold=hold or rc not in (0,130,-2)
    except KeyboardInterrupt:
        rc=130
    except OSError as exc:
        print(str(exc),file=sys.stderr)
        rc,hold=1,True
    try:
        state_dir().mkdir(mode=0o700,parents=True,exist_ok=True)
        (state_dir()/'refresh').touch()
    except OSError:
        pass
    if hold:
        try: input(f'\n退出码 {rc}  ·  Enter 关闭这个标签 ')
        except (KeyboardInterrupt,EOFError): pass
    return max(0,rc)


if __name__=='__main__':
    raise SystemExit(main())
