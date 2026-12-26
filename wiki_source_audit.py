"""检查 Markdown 资料的引用覆盖与文章复核日期。"""

import argparse
import json
import os
import stat
import sys
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import BinaryIO

try:
    import yaml
except ImportError:
    if __name__ != "__main__":
        raise
    print(
        "Install dependencies with python -m pip install -r requirements.txt",
        file=sys.stderr,
    )
    sys.exit(2)

HEADER_LIMIT = 16 * 1024
RESTRICTED = {
    "private",
    "restricted",
    "secret",
    "secrets",
    "confidential",
    "sensitive",
    "私密",
    "私人",
    "隐私",
    "受限",
    "保密",
}
MESSAGES = {
    "invalid_header": "Invalid, oversized or unterminated YAML header",
    "unreadable": "Article header could not be read",
    "invalid_source": "Invalid, missing or excluded source",
    "no_sources": "No valid sources",
    "invalid_date": "Invalid review date",
    "overdue": "Review overdue",
    "unreferenced": "No valid article reference found",
}


class HeaderLoader(yaml.SafeLoader):
    """拒绝重复键、标签、锚点和过深的嵌套。"""

    depth = 0

    def compose_node(self, parent, index):
        event = self.peek_event()
        if event.anchor or event.tag or self.depth >= 24:
            raise yaml.YAMLError
        self.depth += 1
        node = super().compose_node(parent, index)
        self.depth -= 1
        return node

    def construct_mapping(self, node, deep=False):
        mapping = super().construct_mapping(node, deep)
        if len(mapping) != len(node.value):
            raise yaml.YAMLError
        return mapping


# 保留日期字面量，统一检查带引号与不带引号的字段。
HeaderLoader.add_constructor(
    "tag:yaml.org,2002:timestamp", HeaderLoader.construct_scalar
)


def read_header(stream: BinaryIO) -> dict:
    """只解析文件开头的 UTF-8 元数据，读取量有上限。"""
    first = stream.readline(9)
    if first.removeprefix(b"\xef\xbb\xbf").rstrip(b"\r\n") != b"---":
        return {}
    remaining = HEADER_LIMIT - len(first)
    data = bytearray()
    while remaining:
        line = stream.readline(remaining + 1)
        if not line or len(line) > remaining:
            break
        if line.rstrip(b"\r\n") == b"---":
            if not data.strip():
                return {}
            result = yaml.load(data.decode("utf-8"), Loader=HeaderLoader)
            if isinstance(result, dict) and all(isinstance(k, str) for k in result):
                return result
            break
        data.extend(line)
        remaining -= len(line)
    raise ValueError


def normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def allowed(name: str) -> bool:
    """过滤受限名称、不可显示字符及非标准路径分隔符。"""
    key = normalize(name)
    return (
        bool(key.strip())
        and not key.startswith(".")
        and not any(ch in key for ch in "/\\:")
        and key.partition(".")[0].strip() not in RESTRICTED
        and name.isprintable()
    )


@contextmanager
def directory(path: Path, parent: int | None = None) -> Iterator[int]:
    """逐级打开目录，禁止任何一级符号链接。"""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor or ".", flags, dir_fd=parent)
    try:
        parts = path.parts[1:] if path.anchor else path.parts
        for part in parts:
            if part == "..":
                raise ValueError
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def article_header(parent: int, name: str) -> dict:
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    with os.fdopen(fd, "rb", buffering=0) as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OSError
        return read_header(stream)


def parse_day(value: object) -> date:
    if not isinstance(value, str):
        raise TypeError
    day = date.fromisoformat(value)
    if day.isoformat() != value:
        raise ValueError
    return day


class Audit:
    """先列出处于范围内的原始资料，再按名称匹配引用。"""

    def __init__(self, today: date, exclude: list[str]):
        self.today = today
        self.excluded = {normalize(path.rstrip("/")) for path in exclude}
        self.sources: set[str] = set()
        self.used: set[str] = set()
        self.articles = 0
        self.skipped = 0
        self.issues: list[dict[str, str]] = []

    def issue(self, path: str, code: str, field: str = "") -> None:
        item = {"path": path, "code": code}
        if field:
            item["field"] = field
        self.issues.append(item)

    def check(self, path: str, header: dict) -> None:
        refs = header.get("sources", [])
        if not isinstance(refs, list):
            refs = [refs]
        found = False
        for index, ref in enumerate(refs, 1):
            # 引用只与清单匹配，不能作为文件系统访问参数。
            if isinstance(ref, str) and ref in self.sources:
                self.used.add(ref)
                found = True
            else:
                self.issue(path, "invalid_source", f"sources[{index}]")
        if not found:
            self.issue(path, "no_sources")

        for field in ("review_due", "next_review"):
            if field in header:
                try:
                    if parse_day(header[field]) < self.today:
                        self.issue(path, "overdue", field)
                except (TypeError, ValueError):
                    self.issue(path, "invalid_date", field)

    def scan(self, parent: int, prefix: str, raw: bool) -> None:
        if prefix.count("/") > 64:
            raise ValueError
        for name in sorted(os.listdir(parent)):
            path = f"{prefix}/{name}"
            if not allowed(name) or normalize(path) in self.excluded:
                self.skipped += 1
                continue
            info = os.stat(name, dir_fd=parent, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                with directory(Path(name), parent) as child:
                    self.scan(child, path, raw)
            elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                self.skipped += 1
            elif name.lower().endswith(".md"):
                if raw:
                    self.sources.add(path)
                    continue
                self.articles += 1
                try:
                    header = article_header(parent, name)
                except OSError:
                    self.issue(path, "unreadable")
                except (ValueError, yaml.YAMLError, OverflowError, RecursionError):
                    self.issue(path, "invalid_header")
                else:
                    self.check(path, header)

    def report(self) -> dict:
        """返回可序列化的统计与问题，不附带原始元数据。"""
        unused = sorted(self.sources - self.used)
        return {
            "today": self.today.isoformat(),
            "sources": len(self.sources),
            "referenced": len(self.used),
            "articles": self.articles,
            "skipped": self.skipped,
            "issues": self.issues
            + [{"path": path, "code": "unreferenced"} for path in unused],
        }


def audit(root: Path, today: date, exclude: list[str]) -> dict:
    """按指定日期只读检查一个知识库。"""
    for path in exclude:
        parts = path.rstrip("/").split("/")
        if (
            len(parts) < 2
            or parts[0] not in {"raw", "wiki"}
            or any(p in {"", ".", ".."} for p in parts)
            or any(ch in path for ch in "\\:*?[]")
        ):
            raise ValueError
    checker = Audit(today, exclude)
    with directory(root) as base:
        for name in ("raw", "wiki"):
            with directory(Path(name), base) as child:
                checker.scan(child, name, raw=name == "raw")
    return checker.report()


def display(report: dict) -> None:
    """输出简短统计及带位置的问题说明。"""
    print(
        f"{report['today']} | {report['referenced']}/{report['sources']} sources cited"
        f" | {report['articles']} articles | {report['skipped']} entries skipped"
        f" | {len(report['issues'])} findings"
    )
    for item in report["issues"]:
        field = f" ({item['field']})" if "field" in item else ""
        print(f"{item['path']}{field}  {MESSAGES[item['code']]}")


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        self.exit(2, "Invalid arguments. Use --help for usage.\n")


def main() -> int:
    """命令行入口。发现问题返回 1，无法完成检查返回 2。"""
    parser = Parser(prog="wiki-source-audit", description="Audit Markdown sources.")
    parser.add_argument("root", type=Path, help="directory containing raw/ and wiki/")
    parser.add_argument(
        "--today",
        type=parse_day,
        default=datetime.now().astimezone().date(),
        metavar="YYYY-MM-DD",
    )
    parser.add_argument(
        "--exclude", action="append", default=[], help="skip a relative path"
    )
    parser.add_argument("--json", action="store_true", help="print a JSON report")
    args = parser.parse_args()
    if os.name != "posix" or not hasattr(os, "O_NOFOLLOW"):
        parser.exit(2, "A POSIX system with no-follow file access is required.\n")
    try:
        report = audit(args.root, args.today, args.exclude)
    except (OSError, ValueError, NotImplementedError):
        parser.exit(2, "Check the root, raw/ and wiki/ directories and exclusions.\n")
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        display(report)
    return int(bool(report["issues"]))


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="backslashreplace")
    sys.exit(main())
