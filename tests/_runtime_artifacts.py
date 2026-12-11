"""测试用最小 ``runtime.bin``（qres 容器）构造器。

只生成头、名字表与尾索引，不生成文件块；足以验证
``inspect_compile_artifacts`` 的资源条目判定。格式依据
``docs/re/phase-10d-runtime-resources.md`` §2：24 字节大端头
（``qres`` / 版本 / 尾索引偏移 / 键长 / 名字表偏移 / root 长度）、
名字表 ``[u16 码元数][u32 哈希][UTF-16BE 名字]``、尾索引每槽 14 字节。
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
import struct
from pathlib import Path


def build_qres(entry_names: Sequence[str] | Iterable[str]) -> bytes:
    """构造只含名字表的合法 qres 容器（root 与块流为空）。"""
    names = [str(name) for name in entry_names]
    name_off = 24
    table = bytearray()
    for name in names:
        encoded = name.encode("utf-16-be")
        units = len(encoded) // 2
        table.extend(struct.pack(">HI", units, 0))
        table.extend(encoded)
    tail_off = name_off + len(table)
    slots = b"\x00" * (14 * (len(names) + 1))
    header = struct.pack(">4sIIIII", b"qres", 1, tail_off, 20, name_off, 0)
    return bytes(header + table + slots)


def write_nonempty(path: Path, payload: bytes = b"x") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)


def prepare_compiled_project(
    root: Path,
    *,
    runtime_bin_entries: Sequence[str] = ("1.sr",),
    obj_images: Sequence[str] = (),
) -> Path:
    """创建一个结构完整的厂商编译产物目录。

    ``runtime_bin_entries`` 决定 ``runtime.bin`` 名字表内容；
    ``obj_images`` 决定 ``obj/images/`` 下实际存在的资源文件，
    从而可以模拟「资源已生成但未打进 runtime.bin」的残缺编译。
    """
    write_nonempty(root / "obj" / "1.sr", b"sr")
    write_nonempty(root / "obj" / "runtime.db", b"obj-db")
    write_nonempty(root / "runtime.ini", b"ini")
    write_nonempty(root / "runtime.db", b"runtime-db")
    for name in obj_images:
        write_nonempty(root / "obj" / "images" / name, b"resource")
    write_nonempty(root / "runtime.bin", build_qres(runtime_bin_entries))
    write_nonempty(root / "demo.hmiproj", b"SQLite format 3\x00")
    return root