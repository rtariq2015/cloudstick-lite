#!/usr/bin/env python3
"""Fail startup when the unit's deny-unlisted-listeners policy is not enforced."""

import errno
import socket


def enforced():
    for family, address in ((socket.AF_INET, "0.0.0.0"), (socket.AF_INET, "127.0.0.1"),
                            (socket.AF_INET6, "::"), (socket.AF_INET6, "::1")):
        try:
            probe = socket.socket(family, socket.SOCK_STREAM)
        except OSError as error:
            if family == socket.AF_INET6 and error.errno in (errno.EAFNOSUPPORT, errno.EPROTONOSUPPORT):
                continue
            return False
        with probe as bound_socket:
            try:
                bound_socket.bind((address, 0))
            except OSError as error:
                if error.errno not in (errno.EPERM, errno.EACCES):
                    return False
            else:
                return False
    return True


if __name__ == "__main__":
    if not enforced():
        raise SystemExit("Refusing to start: unexpected-listener blocking is unavailable.")
