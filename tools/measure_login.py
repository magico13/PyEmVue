"""Time PyEmVue.login() up to Cognito's rejection of a made-up user. No credentials.

Usage: DEAD=<n> python tools/measure_login.py
DEAD=n puts n black-holed addresses (TEST-NET-1, packets dropped) ahead of the real
address when resolving cognito-idp.us-east-2.amazonaws.com, to show how unreachable
DNS results (typically AAAA records on a host without working IPv6) multiply into
connect timeouts.
"""
import os
import socket
import time

import pyemvue

HOST = "cognito-idp.us-east-2.amazonaws.com"
dead = int(os.environ.get("DEAD", "0"))
real = socket.getaddrinfo


def gai(host, port, *a, **k):
    res = real(host, port, *a, **k)
    if host == HOST and dead:
        v4 = [r for r in res if r[0] == socket.AF_INET][:1]
        bad = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (f"192.0.2.{i + 1}", port))
            for i in range(dead)
        ]
        return bad + v4
    return res


socket.getaddrinfo = gai
t = time.perf_counter()
ok = pyemvue.PyEmVue().login(username="nobody-test-zzz@example.invalid", password="x" * 12)
print(
    f"pyemvue {pyemvue.__version__ if hasattr(pyemvue, '__version__') else '?'} "
    f"DEAD={dead} login()={ok} took {time.perf_counter() - t:.2f}s"
)
