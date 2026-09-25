"""Sanitize bracketed IPv6 literals from proxy env vars before httpx import.

httpx crashes at Client construction time on entries like `[::1]` in
NO_PROXY (InvalidURL: Invalid port). The test suite never touches the
network, so dropping the bracketed entries here is safe.
"""
import os

for _var in ("NO_PROXY", "no_proxy"):
    _val = os.environ.get(_var)
    if _val and ("[" in _val or "]" in _val):
        os.environ[_var] = ",".join(
            part for part in _val.split(",") if "[" not in part and "]" not in part
        )
