"""Use one native SSH login to enroll a public key on a saved workbench host."""

import base64
import getpass
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile

import catalog
import sources


# Keep existing entries (including entries with restrictions) byte-for-byte.
INSTALL_SCRIPT = r"""
set -eu
umask 077
IFS=' ' read -r algorithm blob
cd "$HOME"
[ ! -L .ssh ]
mkdir -p .ssh
cd .ssh
[ ! -L authorized_keys ] && { [ ! -e authorized_keys ] || [ -f authorized_keys ]; } || exit 1
exec 9>>authorized_keys
[ -r authorized_keys ]
if command -v flock >/dev/null 2>&1; then
    flock -x -w 5 9
else
    attempts=0
    until mkdir .kitty-key-enroll.lock 2>/dev/null; do
        attempts=$((attempts + 1))
        [ "$attempts" -lt 6 ] || exit 1
        sleep 1
    done
    trap 'rmdir .kitty-key-enroll.lock' 0
fi
if awk -v a="$algorithm" -v b="$blob" '
    { for (i=1; i<NF; i++) if ($i == a && $(i+1) == b) seen=1 }
    END { exit seen ? 0 : 1 }' authorized_keys; then
    printf '%s\n' kitty-key-present
else
    [ "$?" -eq 1 ] || exit 1
    if [ -s authorized_keys ] && [ -n "$(tail -c 1 authorized_keys)" ]; then
        printf '\n' >&9
    fi
    printf '%s %s\n' "$algorithm" "$blob" >&9
    printf '%s\n' kitty-key-added
fi
"""
INSTALL_COMMAND = 'sh -c ' + shlex.quote(INSTALL_SCRIPT)
AUX_OPTIONS = ('-o', 'ClearAllForwardings=yes', '-o', 'PermitLocalCommand=no',
               '-o', 'RemoteCommand=none')
QUIET = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
PUBLIC_ALGORITHMS = {b'ssh-ed25519', b'ssh-rsa', b'ecdsa-sha2-nistp256',
                     b'ecdsa-sha2-nistp384', b'ecdsa-sha2-nistp521',
                     b'sk-ssh-ed25519@openssh.com', b'sk-ecdsa-sha2-nistp256@openssh.com'}


def saved(host):
    if 'ssh:' + host.label in (catalog.prefs().get('favorites') or ()):
        return True
    for alias in sources.configured_hosts():
        if alias.target.casefold() == host.target.casefold():
            return host.port is None or str(host.port) == sources.ssh_settings(alias)['port']
    return False


def public_key(host, settings):
    """Read a public companion of an IdentityFile configured for this destination."""
    tokens = {'%': '%', 'd': str(Path.home()), 'h': settings['hostname'],
              'n': host.target, 'p': settings['port'], 'r': settings['user'],
              'u': getpass.getuser()}
    for name in settings.get('identityfile', []):
        name = re.sub(r'%([%dhnpru])', lambda m: tokens[m[1]], name)
        identity = Path(os.path.expandvars(name)).expanduser()
        path = identity if identity.suffix == '.pub' else Path(str(identity) + '.pub')
        if not identity.is_file() or not path.is_file():
            continue
        try:
            with path.open('rb') as pub:
                record = pub.read(16385)
            if len(record) > 16384 or len(record.splitlines()) != 1:
                continue
            algorithm, blob, *_ = record.split()
            if algorithm not in PUBLIC_ALGORITHMS:
                continue
            wire = base64.b64decode(blob, validate=True)
            if wire.startswith(len(algorithm).to_bytes(4, 'big') + algorithm) and len(wire) > 4 + len(algorithm):
                return algorithm + b' ' + blob + b'\n'
        except (OSError, ValueError):
            continue
    return None


def command(host, *options, remote=None):
    ssh, *destination = host.command()
    return [ssh, *options, *destination, *([remote] if remote else [])]


def key_status(host):
    """Test a fresh transport. A working password-authenticated socket proves nothing here."""
    args = command(host, '-vT', '-S', 'none', '-o', 'ControlMaster=no',
                   '-o', 'ControlPersist=no', '-o', 'ForkAfterAuthentication=no',
                   '-o', 'BatchMode=yes', '-o', 'PreferredAuthentications=publickey',
                   '-o', 'StrictHostKeyChecking=yes', '-o', 'UpdateHostKeys=no',
                   '-o', 'ConnectTimeout=6', '-o', 'ConnectionAttempts=1',
                   '-o', 'ForwardAgent=no', '-o', 'ForwardX11=no', *AUX_OPTIONS, remote='true')
    try:
        test = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.PIPE, timeout=12, start_new_session=True,
                              env={**os.environ, 'LC_ALL': 'C', 'SSH_ASKPASS_REQUIRE': 'never'})
    except (OSError, subprocess.TimeoutExpired):
        return 'unknown'
    log = test.stderr
    if test.returncode == 0 or re.search(rb'^Authenticated to .* using "publickey"\.', log, re.M):
        return 'ready'
    if b'partial success' in log.lower():
        return 'additional'
    offered = re.findall(rb'^debug1: Authentications that can continue: ([\w,-]+)', log, re.M)
    if b'Permission denied' in log and offered:
        return 'missing' if b'publickey' in offered[-1].split(b',') else 'unavailable'
    return 'unknown'


def notice(message):
    print('SSH 快连 · ' + message, file=sys.stderr, flush=True)


def enroll(host, sock, key):
    status = key_status(host)
    if status == 'ready':
        return
    if status == 'missing':
        try:
            answer = input(f'将本机公钥加入 {host.label} 的 authorized_keys？ [y/N] › ')
        except EOFError:
            return
        if answer.strip().lower() not in ('y', 'yes', '是'):
            return
        args = command(host, '-T', '-S', sock, '-o', 'ControlMaster=no', '-o', 'ProxyCommand=false',
                       '-o', 'BatchMode=yes', '-o', 'ForwardAgent=no', '-o', 'ForwardX11=no',
                       *AUX_OPTIONS, remote=INSTALL_COMMAND)
        try:
            result = subprocess.run(args, input=key, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    timeout=12, start_new_session=True)
        except (OSError, subprocess.TimeoutExpired):
            result = None
        confirmed = (result is not None and result.returncode == 0 and
                     any(line in (b'kitty-key-added', b'kitty-key-present') for line in result.stdout.splitlines()))
        if not confirmed:
            notice('远端未确认写入公钥，继续进入本次会话。')
            return
        status = key_status(host)
        if status == 'ready':
            notice('已用独立连接验证免密登录。')
            return
    if status == 'additional':
        notice('服务器要求额外认证，连接时请按提示完成。')
    elif status == 'unavailable':
        notice('服务器未提供公钥认证，继续进入本次会话。')
    else:
        notice('暂未验证公钥登录，继续进入本次会话。')


def active_master(host, path):
    if not path or path == 'none':
        return False
    try:
        return subprocess.run(command(host, '-S', path, '-O', 'check'),
                              timeout=3, **QUIET).returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        return False


def enrollment_settings(host):
    if not sys.stdin.isatty() or not saved(host):
        return None
    config = sources.ssh_settings(host)
    allowed = config.get('preferredauthentications', 'publickey').split(',')
    if (config.get('pubkeyauthentication') in ('no', 'false') or 'publickey' not in allowed
            or config.get('sessiontype', 'default') != 'default'
            or config.get('batchmode') == 'yes' or config.get('forkafterauthentication') == 'yes'):
        return None
    key = public_key(host, config)
    return (config, key) if key else None


def connect(host):
    # Normal logins never inspect identities or change a server's authorized_keys.
    if os.environ.get('KITTY_HUB_ENROLL_KEY') != '1':
        return subprocess.run(host.command()).returncode
    try:
        settings = enrollment_settings(host)
    except (OSError, RuntimeError, ValueError):
        settings = None
    if settings is None:
        return subprocess.run(host.command()).returncode
    config, key = settings

    # The interactive shell retains the original alias, port, forwarding and terminal settings.
    def session(sock):
        enroll(host, sock, key)
        return subprocess.run(command(host, '-S', sock, '-o', 'ControlMaster=no')).returncode

    configured = config.get('controlpath')
    if active_master(host, configured):
        return session(configured)
    try:
        directory = tempfile.TemporaryDirectory(prefix='kitty-ssh-', dir='/tmp')
    except OSError:
        return subprocess.run(host.command()).returncode
    with directory:
        sock = os.path.join(directory.name, 's')
        try:
            # Native OpenSSH handles the host-key check and all authentication prompts on the tty.
            master = subprocess.run(command(host, '-M', '-fN', '-S', sock, '-o', 'ControlPersist=60',
                                            *AUX_OPTIONS))
            if master.returncode:
                return master.returncode
            return session(sock)
        finally:
            # A split already using the master must be able to finish its own session.
            if os.path.exists(sock):
                try:
                    subprocess.run(command(host, '-S', sock, '-O', 'stop'), timeout=3, **QUIET)
                except (OSError, subprocess.TimeoutExpired):
                    pass
