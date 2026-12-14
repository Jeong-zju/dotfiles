"""Let the local kitty parent read this short-lived Bash child's environment on demand."""
import os
import socket
import struct


def address(shell_pid):
    return '\0kitty-pane-{}-{}'.format(os.getuid(), shell_pid)


if __name__ == '__main__':
    try:
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(2)
            sock.connect(address(os.getppid()))
            _, uid, _ = struct.unpack('3i', sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            if uid == os.getuid():
                sock.recv(1)
    except OSError:
        pass
