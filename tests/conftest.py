"""Test-session bootstrap.

Sanitizes bracketed IPv6 literals out of NO_PROXY/no_proxy before any
httpx import: httpx builds its Client at import time with trust_env=True
and crashes on entries like `[::1]` (InvalidURL: Invalid port: ':1]').
"""
import os

for _var in ("NO_PROXY", "no_proxy"):
    _val = os.environ.get(_var)
    if _val:
        _parts = [
            p for p in _val.split(",")
            if not (p.strip().startswith("[") and p.strip().endswith("]"))
        ]
        os.environ[_var] = ",".join(_parts)
