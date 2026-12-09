#!/usr/bin/env python3
"""对照 BIT 原版 xencode 是否一致。"""
import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from auto_login import srun_base64, xencode  # noqa: E402


def orig_xencode(msg: str, key: str) -> str:
    def ordat(m, idx):
        return ord(m[idx]) if len(m) > idx else 0

    def sencode(m, is_key):
        l = len(m)
        pwd = [
            ordat(m, i)
            | ordat(m, i + 1) << 8
            | ordat(m, i + 2) << 16
            | ordat(m, i + 3) << 24
            for i in range(0, l, 4)
        ]
        if is_key:
            pwd.append(l)
        return pwd

    def lencode(m, is_key):
        l = len(m)
        ll = (l - 1) << 2
        if is_key:
            mm = m[l - 1]
            if mm < ll - 3 or mm > ll:
                return ""
            ll = mm
        for i in range(l):
            m[i] = (
                chr(m[i] & 0xFF)
                + chr(m[i] >> 8 & 0xFF)
                + chr(m[i] >> 16 & 0xFF)
                + chr(m[i] >> 24 & 0xFF)
            )
        s = "".join(m)
        return s[0:ll] if is_key else s

    if msg == "":
        return ""
    pwd = sencode(msg, True)
    pwdk = sencode(key, False)
    if len(pwdk) < 4:
        pwdk = pwdk + [0] * (4 - len(pwdk))
    n = len(pwd) - 1
    z = pwd[n]
    y = pwd[0]
    c = 0x86014019 | 0x183639A0
    m = e = p = d = 0
    q = math.floor(6 + 52 / (n + 1))
    while 0 < q:
        d = d + c & (0x8CE0D9BF | 0x731F2640)
        e = d >> 2 & 3
        p = 0
        while p < n:
            y = pwd[p + 1]
            m = z >> 5 ^ y << 2
            m = m + ((y >> 3 ^ z << 4) ^ (d ^ y))
            m = m + (pwdk[(p & 3) ^ e] ^ z)
            pwd[p] = pwd[p] + m & (0xEFB8D130 | 0x10472ECF)
            z = pwd[p]
            p = p + 1
        y = pwd[0]
        m = z >> 5 ^ y << 2
        m = m + ((y >> 3 ^ z << 4) ^ (d ^ y))
        m = m + (pwdk[(p & 3) ^ e] ^ z)
        pwd[n] = pwd[n] + m & (0xBB390742 | 0x44C6F8BD)
        z = pwd[n]
        q = q - 1
    return lencode(pwd, False)


def main() -> int:
    msg = (
        '{"username":"201600000000@cmcc","password":"test-password",'
        '"ip":"10.128.96.249","acid":"1","enc_ver":"srun_bx1"}'
    )
    token = "e6843f26b8544327a3a25978dd3c5f89e6b745df1732993b88fe082c13a34cb9"
    a = srun_base64(xencode(msg, token))
    b = srun_base64(orig_xencode(msg, token))
    print("ours :", a)
    print("orig :", b)
    print("match:", a == b)
    return 0 if a == b else 1


if __name__ == "__main__":
    raise SystemExit(main())
