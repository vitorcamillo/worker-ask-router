#!/usr/bin/env python3
"""Emit exact filesystem paths for live pathname Unix sockets as NUL records."""
import os
import socket
import stat
import struct
import sys


def _dev_number(device):
    # UNIX_DIAG_VFS traz o dev_t interno do kernel (MINORBITS = 20)
    return ((os.major(device) << 20) | os.minor(device)) & 0xFFFFFFFF


def _diagnostics():
    # NETLINK_SOCK_DIAG / SOCK_DIAG_BY_FAMILY, requesting name and VFS identity.
    # Sem netlink não há como provar identidade: a exceção falha fechado.
    netlink = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, 4)
    try:
        netlink.bind((0, 0))
        seq = 1
        request = struct.pack(
            "=BBHIII2I", socket.AF_UNIX, 0, 0, 0xFFFFFFFF, 0, 3,
            0xFFFFFFFF, 0xFFFFFFFF)
        netlink.send(struct.pack("=IHHII", 16 + len(request), 20, 0x301,
                                 seq, 0) + request)
        while True:
            data = netlink.recv(1 << 20)
            offset = 0
            while offset + 16 <= len(data):
                length, kind, _flags, msg_seq, _pid = struct.unpack_from(
                    "=IHHII", data, offset)
                if length < 16 or offset + length > len(data):
                    raise RuntimeError("invalid netlink response")
                payload = data[offset + 16:offset + length]
                offset += (length + 3) & ~3
                if msg_seq != seq:
                    continue
                if kind == 3:  # NLMSG_DONE
                    return
                if kind == 2:  # NLMSG_ERROR
                    raise RuntimeError("unix_diag request failed")
                if kind != 20 or len(payload) < 16:
                    continue
                _family, _type, _state, _pad, inode, _cookie = struct.unpack_from(
                    "=BBBBI8s", payload)
                attrs = {}
                pos = 16
                while pos + 4 <= len(payload):
                    alen, atype = struct.unpack_from("=HH", payload, pos)
                    if alen < 4 or pos + alen > len(payload):
                        raise RuntimeError("invalid unix_diag attribute")
                    attrs[atype & 0x3FFF] = payload[pos + 4:pos + alen]
                    pos += (alen + 3) & ~3
                name = attrs.get(0, b"")  # UNIX_DIAG_NAME
                vfs = attrs.get(1)  # UNIX_DIAG_VFS
                # Abstract names begin with NUL; @ is a legal pathname byte.
                if not name or name[:1] == b"\0":
                    continue
                # Socket aceito herda o nome do listener mas não tem arquivo:
                # o caminho só alcança o listener, que vem com VFS próprio.
                if vfs is None:
                    continue
                if len(vfs) < 8:
                    raise RuntimeError("invalid VFS identity")
                vfs_inode, vfs_device = struct.unpack_from("=II", vfs)
                yield inode, name.rstrip(b"\0"), vfs_inode, vfs_device
    finally:
        netlink.close()


def _matches(path, inode, device):
    try:
        info = os.stat(path)
    except OSError:
        return False
    return (stat.S_ISSOCK(info.st_mode)
            and (info.st_ino & 0xFFFFFFFF) == inode
            and _dev_number(info.st_dev) == device)


def _owners(inode):
    marker = "socket:[%d]" % inode
    try:
        pids = os.listdir("/proc")
    except OSError as exc:
        raise RuntimeError("cannot enumerate socket owners") from exc
    for pid in pids:
        if not pid.isdigit():
            continue
        fds = "/proc/%s/fd" % pid
        try:
            names = os.listdir(fds)
        except OSError:
            continue
        for fd in names:
            try:
                if os.readlink(os.path.join(fds, fd)) == marker:
                    yield "/proc/%s/cwd" % pid
            except OSError:
                continue


def main():
    paths = set()
    for inode, raw_name, vfs_inode, vfs_device in _diagnostics():
        name = os.fsdecode(raw_name)
        if os.path.isabs(name):
            # arquivo sumido ou trocado: o socket antigo não é mais alcançável
            # por esse nome; o socket que estiver lá tem a própria entrada.
            try:
                real = os.path.realpath(name, strict=True)
            except OSError:
                continue
            if stat.S_ISSOCK(os.stat(real).st_mode):
                paths.add(os.fsencode(real))
            continue
        # relativo: só vale o arquivo do cwd de um dono com o mesmo inode VFS
        # (homônimo após chdir não conta); sem prova, falha fechado.
        resolved = None
        for cwd in _owners(inode):
            try:
                candidate = os.path.realpath(os.path.join(cwd, name), strict=True)
            except OSError:
                continue
            if _matches(candidate, vfs_inode, vfs_device):
                resolved = candidate
                break
        if resolved is None:
            raise RuntimeError("relative socket path cannot be proven")
        paths.add(os.fsencode(resolved))
    for path in sorted(paths):
        sys.stdout.buffer.write(path + b"\0")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit(1)
