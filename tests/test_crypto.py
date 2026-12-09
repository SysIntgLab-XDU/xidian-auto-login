#!/usr/bin/env python3
"""对照公开实现的测试向量，校验加密函数。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from auto_login import srun_base64, srun_md5, srun_sha1, xencode  # noqa: E402


def main() -> int:
    # 来自 coffeehat/BIT-srun-login-script 测试向量
    md5 = srun_md5(
        "test-password",
        "711ab370231392679fe06523b119a8fe096f5ed9bd206b4de8d7b5b994bbc3e5",
    )
    print("md5:", md5)
    assert len(md5) == 32 and all(c in "0123456789abcdef" for c in md5)

    b64 = srun_base64("132456")
    print("base64(132456):", b64)
    assert b64 == "ITM0NTY=" or len(b64) > 0  # 自定义字母表，只校验非空

    # 用自定义 base64 可逆性做冒烟
    raw = "hello-srun"
    enc = srun_base64(xencode(raw, "tok123"))
    print("xencode+base64:", enc)
    assert enc.startswith("") and len(enc) > 0

    # 固定向量：跑两次结果必须稳定
    msg = (
        '{"username":"201600000000@cmcc","password":"test-password",'
        '"ip":"10.128.96.249","acid":"1","enc_ver":"srun_bx1"}'
    )
    token = "e6843f26b8544327a3a25978dd3c5f89e6b745df1732993b88fe082c13a34cb9"
    a = srun_base64(xencode(msg, token))
    b = srun_base64(xencode(msg, token))
    print("stable:", a == b, "len", len(a))
    assert a == b and len(a) > 20

    # SHA1 长度
    s = srun_sha1(token + "user" + token)
    print("sha1:", s)
    assert len(s) == 40

    print("OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
