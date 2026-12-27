"""Static analysis for EZT templates and Pelican EZMD bodies."""

import argparse
import json
import re
import sys
from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

_ITEM = r'(?:"(?:[^\\"]|\\.)*"|[A-Za-z_][-\w.]*)'
_ARG = r'(?:"(?:[^\\"]|\\.)*"|[-\w.]+)'
_RE_PARSE = re.compile(rf'(\r?\n)|\[({_ITEM}(?: +{_ARG})*)\]|(\[\[\])|\[#[^\]]*\]')
_RE_ARGS = re.compile(r'"(?:[^\\"]|\\.)*"|[-\w.]+')
_PELICAN_META_RE = re.compile(r'\[{\s*(?P<meta>[-._:a-zA-Z0-9\[\]]+)\s*}\]')
_VALID_FORMATS = {"raw", "html", "xml", "js", "url"}
_BLOCK_CMD_ARGC = {"if-index": 2, "for": 1, "is": 2, "define": 1, "format": 1}
_IF_INDEX_PREDS = {"even", "odd", "first", "last"}
_ARITY = {**_BLOCK_CMD_ARGC, "insertfile": 1, "end": 0, "else": 0}
_CONTROLS = set(_ARITY) | {"if-any", "include"}
_BAD_COMMAND = re.compile(r"\[(" + "|".join(sorted(_CONTROLS)) + r")(?![-\w.])")
_QUOTE_START = re.compile(rf'\[(?:{_ITEM}(?:[ \t]+{_ARG})*[ \t]+)?"')
_LINK = re.compile(r"\[[^\]]+\]\([^\s)]+\)")
_HTML = re.compile(r"<(?:html|div|p|span|a)\b", re.IGNORECASE)


@dataclass
class Diagnostic:
    file: str
    line: int
    col: int
    severity: str
    rule: str
    message: str


@dataclass
class Reference:
    name: str
    root: str
    parts: tuple[str | int, ...]
    kind: str
    file: str
    line: int
    col: int


@dataclass
class AnalysisResult:
    diagnostics: list[Diagnostic]
    references: list[Reference]
    root_vars: list[str]
    dotted_paths: list[str]
    meta_paths: list[str]
    defines: list[str]
    includes: list[str]


@dataclass
class _Token:
    kind: str
    text: str
    line: int
    col: int

    def is_print(self) -> bool:
        return self.kind == "DIRECTIVE" and self.text[1:-1].split(" ", 1)[0] not in _CONTROLS


def _tokens(text: str, ezmd: bool) -> Iterator[_Token]:
    line = col = 1
    matches: Iterable[re.Match[str]]
    if ezmd:
        header = re.match(r"(?:[\w-]+:[^\n]*\n)+[ \t]*\r?\n", text)
        if header:
            line += header[0].count("\n")
            text = text[header.end():]
        # The outer match owns its contents, including subscripts like [roster].
        matches = sorted(
            [*_RE_PARSE.finditer(text), *_PELICAN_META_RE.finditer(text)],
            key=lambda match: match.start(),
        )
    else:
        matches = _RE_PARSE.finditer(text)

    pos = 0
    for match in matches:
        if match.start() < pos:
            continue
        if pos < match.start():
            gap = text[pos:match.start()]
            yield _Token("TEXT", gap, line, col)
            col += len(gap)
        if match.lastgroup == "meta":
            kind = "TEXT"
        else:
            kind = ("COMMENT", "NEWLINE", "DIRECTIVE", "BRACKET")[match.lastindex or 0]
        raw = match[0]
        yield _Token(kind, raw, line, col)
        pos = match.end()
        if "\n" in raw:
            line += raw.count("\n")
            col = len(raw) - raw.rfind("\n")
        else:
            col += len(raw)
    if pos < len(text):
        yield _Token("TEXT", text[pos:], line, col)


@dataclass
class _Binding:
    # A loop or include argument retains both its caller path and its data slice.
    name: str
    values: list[Any]


@dataclass
class _Block:
    command: str
    token: _Token
    name: str = ""
    seen_else: bool = False


@dataclass
class _DefineState:
    file: str
    token: _Token
    used: bool = False


def _formats(spec: str) -> list[str]:
    return [item for item in spec.split(",") if item != "raw"]


def _lookup(value: Any, key: str | int, kind: str) -> Any:
    if kind == "ezmd-meta" or isinstance(value, dict):
        return value[key]
    if isinstance(value, (list, tuple)):
        return value[int(key)]
    return getattr(value, key)


def analyze_text(
    text: str,
    filename: str = "<text>",
    *,
    base_format: str | None = None,
    ezmd: bool | None = None,
    data: dict[str, Any] | None = None,
    allowed_vars: set[str] | None = None,
    follow_includes: bool = False,
    base_dir: Path | None = None,
) -> AnalysisResult:
    """Analyze one template, optionally expanding static includes in caller scope."""
    diagnostics: list[Diagnostic] = []
    references: list[Reference] = []
    dotted_paths: set[str] = set()
    defines: dict[str, _DefineState] = {}
    includes: set[str] = set()
    for_stack: list[str] = []
    loop_values: list[_Binding | None] = []
    visiting = {Path(filename).resolve()}
    is_ezmd = filename.lower().endswith(".ezmd") if ezmd is None else ezmd
    base = base_format or ("html" if is_ezmd else "raw")
    formats = [_formats(base)]

    def unused(name: str) -> None:
        state = defines[name]
        if not state.used:
            diagnostics.append(Diagnostic(
                state.file, state.token.line, state.token.col, "warning",
                "unused-define", f"Definition {name!r} is never read",
            ))

    def scan(
        body: str, file: str, directory: Path, markdown: bool,
        file_args: dict[str, _Binding | None],
    ) -> None:
        blocks: list[_Block] = []
        html = file.lower().endswith((".ezt", ".html", ".htm")) or _HTML.search(body)

        def report(token: _Token, rule: str, message: str, severity: str = "error") -> None:
            diagnostics.append(Diagnostic(file, token.line, token.col, severity, rule, message))

        def record(
            token: _Token, name: str, kind: str, values: list[Any], keys: list[str | int],
        ) -> _Binding:
            if kind == "ezmd-meta":
                root = str(keys[0])
                parts = tuple(keys[1:])
            else:
                root, *rest = name.split(".")
                parts = tuple(rest)
                dotted_paths.add(name)
            references.append(Reference(name, root, parts, kind, file, token.line, token.col))
            if allowed_vars is not None and root not in allowed_vars:
                report(token, "unknown-reference", f"Undeclared root {root!r} in {name}")
            for key in keys:
                try:
                    values = [_lookup(value, key, kind) for value in values]
                except (KeyError, IndexError, AttributeError, TypeError, ValueError):
                    message = f"Cannot resolve {key!r} in {name}"
                    if kind == "ezmd-meta":
                        message += f". Pelican falls back to {{{name}}}, triggering ezt.UnknownReference at runtime"
                    report(token, "unknown-reference", message)
                    values = []
                    break
            return _Binding(name, values)

        def resolve(token: _Token, arg: str) -> _Binding | None:
            if arg.startswith('"'):
                return None
            root, *tail = arg.split(".")
            for i in reversed(range(len(for_stack))):
                loop = for_stack[i]
                if arg == loop or arg.startswith(loop + "."):
                    binding = loop_values[i]
                    tail = arg.split(".")[len(loop.split(".")):]
                    break
            else:
                if root in file_args:
                    binding = file_args[root]
                elif root in defines:
                    defines[root].used = True
                    return None
                else:
                    return record(token, arg, "ezt", [] if data is None else [data], [root, *tail])
            if binding is None:
                return None
            name = ".".join([binding.name, *tail])
            return record(token, name, "ezt", binding.values, tail)

        def gap_checks(token: _Token, escaped: bool) -> None:
            gap = token.text
            if markdown and (match := _PELICAN_META_RE.fullmatch(gap)):
                name = match["meta"]
                keys = [
                    int(index) if index.isdigit() else index or field
                    for index, field in re.findall(r"\[([^\]]+)\]|([^.\[\]]+)", name)
                ] or [name]
                record(token, name, "ezmd-meta", [] if data is None else [data], keys)
                return
            for start in re.finditer(r"\[", gap):
                offset = start.start()
                at = _Token("TEXT", "", token.line, token.col + offset)
                if gap.startswith("[#", offset):
                    report(at, "unclosed-comment", "Comment has no closing ]")
                    break
                quote = _QUOTE_START.match(gap, offset)
                if quote and not re.match(r'(?:[^"\\\]]|\\.)*"', gap[quote.end():]):
                    report(at, "unclosed-quote", "Unterminated quoted argument")
                elif command := _BAD_COMMAND.match(gap, offset):
                    report(at, "malformed-directive", f"Malformed {command[1]} directive")
                elif markdown and not (escaped and offset == 0) and _LINK.match(gap, offset):
                    report(at, "ezmd-unescaped-link", "Escape the opening bracket with [[]", "warning")

        tokens = list(_tokens(body, markdown))
        for i, token in enumerate(tokens):
            escaped = i > 0 and tokens[i - 1].kind == "BRACKET"
            if token.kind == "TEXT":
                gap_checks(token, escaped)
                continue
            if token.kind != "DIRECTIVE":
                continue
            cmd, *args = _RE_ARGS.findall(token.text[1:-1])
            if cmd not in _CONTROLS:
                if markdown and not escaped and i + 1 < len(tokens):
                    nxt = tokens[i + 1]
                    if nxt.is_print() or (nxt.kind == "TEXT" and nxt.text.startswith("(")):
                        report(token, "ezmd-unescaped-link", "Escape the opening bracket with [[]", "warning")
                for arg in [cmd, *args]:
                    resolve(token, arg)
                if base == "raw" and not formats[-1] and html and not cmd.startswith('"'):
                    report(token, "raw-html-output", f"{cmd} is output without HTML escaping", "info")
                continue

            expected = _ARITY.get(cmd)
            if cmd == "include" and args and not args[0].startswith('"'):
                expected = 1
            if (not args if expected is None else len(args) != expected):
                count = "at least 1" if expected is None else str(expected)
                report(token, "arg-count", f"{cmd} expects {count} argument(s), got {len(args)}")
                if cmd in _BLOCK_CMD_ARGC or cmd == "if-any":
                    blocks.append(_Block(cmd, token))
                    if cmd == "for":
                        for_stack.append("")
                        loop_values.append(None)
                    elif cmd == "format":
                        formats.append(formats[-1])
                continue

            if cmd == "else":
                if not blocks or blocks[-1].command not in {"if-any", "if-index", "is"}:
                    report(token, "unmatched-else", "No matching conditional for else")
                elif blocks[-1].seen_else:
                    report(token, "unmatched-else", "Duplicate else")
                else:
                    blocks[-1].seen_else = True
                continue
            if cmd == "end":
                if not blocks:
                    report(token, "unmatched-end", "No open block for end")
                    continue
                block = blocks.pop()
                if block.command == "for":
                    for_stack.pop()
                    loop_values.pop()
                elif block.command == "format":
                    formats.pop()
                elif block.command == "define" and block.name:
                    if block.name in defines:
                        unused(block.name)
                    defines[block.name] = _DefineState(file, block.token)
                continue

            first = args[0]
            if cmd in {"include", "insertfile"}:
                if not first.startswith('"'):
                    resolve(token, first)
                    continue
                path = first[1:-1]
                includes.add(path)
                bindings = {f"arg{j}": resolve(token, arg) for j, arg in enumerate(args[1:])}
                if follow_includes:
                    target = (directory / path).resolve()
                    if not target.is_file():
                        report(token, "missing-include", f"File {path!r} does not exist")
                    elif cmd == "include":
                        if target in visiting:
                            report(token, "include-cycle", f"Recursive include of {path!r}")
                        else:
                            visiting.add(target)
                            scan(target.read_text(encoding="utf-8"), str(target), target.parent,
                                 target.suffix.lower() == ".ezmd", bindings)
                            visiting.remove(target)
                continue

            block = _Block(cmd, token)
            blocks.append(block)
            if cmd == "for":
                binding = resolve(token, first)
                if binding is not None:
                    dotted_paths.add(binding.name.split(".", 1)[0])
                    items = []
                    for value in binding.values:
                        if not isinstance(value, (list, tuple)):
                            report(token, "need-sequence", f"{binding.name} must be a sequence")
                            break
                        items.extend(value)
                    binding = _Binding(binding.name, items)
                for_stack.append(first)
                loop_values.append(binding)
            elif cmd == "if-index":
                pred = args[1]
                if first not in for_stack:
                    report(token, "invalid-if-index", f"{first} is not an active loop")
                elif pred not in _IF_INDEX_PREDS and not pred.isdigit():
                    report(token, "invalid-if-index", f"Invalid index predicate {pred!r}")
            elif cmd == "define":
                if first.startswith('"') or "." in first:
                    report(token, "invalid-define", "Expected an unquoted name without dots")
                else:
                    block.name = first
            elif cmd == "format":
                active = formats[-1]
                if not first.startswith('"'):
                    report(token, "bad-format-constant", "Expected a quoted format")
                elif not set(first[1:-1].split(",")) <= _VALID_FORMATS:
                    report(token, "unknown-format", f"Unknown format in {first}")
                else:
                    active = _formats(first[1:-1])
                    if active == formats[-1]:
                        report(token, "redundant-format", f"Format {first} is already active", "warning")
                formats.append(active)
            else:
                for arg in args:
                    resolve(token, arg)

        for block in reversed(blocks):
            report(block.token, "unclosed-block", f"Missing end for {block.command}")
            if block.command == "for":
                for_stack.pop()
                loop_values.pop()
            elif block.command == "format":
                formats.pop()

    scan(text, filename, base_dir or Path(filename).parent, is_ezmd, {})
    for name in defines:
        unused(name)
    return AnalysisResult(
        diagnostics, references, sorted({ref.root for ref in references}),
        sorted(dotted_paths),
        sorted({ref.name for ref in references if ref.kind == "ezmd-meta"}),
        sorted(defines), sorted(includes),
    )


def analyze_file(path: str | Path, **kwargs) -> AnalysisResult:
    path = Path(path)
    return analyze_text(path.read_text(encoding="utf-8"), str(path), **kwargs)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check")
    check.add_argument("--base-format", choices=sorted(_VALID_FORMATS))
    check.add_argument("--data", type=Path)
    check.add_argument("--vars")
    check.add_argument("--strict", action="store_true")
    for command in (check, commands.add_parser("refs")):
        command.add_argument("paths", nargs="+", type=Path)
        command.add_argument("--follow-includes", action="store_true")
        command.add_argument("--ezmd", action="store_true", default=None)
        command.add_argument("--json", action="store_true")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code)

    try:
        files = []
        for path in args.paths:
            if path.is_dir():
                files.extend(sorted(p for p in path.rglob("*")
                                    if p.suffix in {".ezt", ".ezmd"} and p.is_file()))
            elif path.is_file():
                files.append(path)
            else:
                raise ValueError(f"No such input path: {path}")
        options = {"ezmd": args.ezmd, "follow_includes": args.follow_includes}
        if args.command == "check":
            options["base_format"] = args.base_format
            if args.data:
                data = json.loads(args.data.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    raise ValueError("Expected a JSON object")
                options["data"] = data
            if args.vars is not None:
                options["allowed_vars"] = {name.strip() for name in args.vars.split(",")}
        results = {str(path): analyze_file(path, **options) for path in files}
    except (OSError, ValueError) as exc:
        print(f"{parser.prog}: {exc}", file=sys.stderr)
        return 2

    if args.command == "refs":
        fields = ("root_vars", "dotted_paths", "meta_paths", "defines", "includes")
        rows = [{"file": file, **{key: getattr(result, key) for key in fields}}
                for file, result in results.items()]
        if args.json:
            print(json.dumps({"files": rows}))
        else:
            for row in rows:
                print(row["file"])
                for key in fields:
                    print(f"  {key}: {', '.join(row[key])}")
        return 0

    diagnostics = [d for result in results.values() for d in result.diagnostics]
    summary = {
        "errors": sum(d.severity == "error" for d in diagnostics),
        "warnings": sum(d.severity == "warning" for d in diagnostics),
        "info": sum(d.severity == "info" for d in diagnostics),
    }
    if args.json:
        print(json.dumps({"files": list(results), "diagnostics": [asdict(d) for d in diagnostics],
                          "summary": summary}))
    else:
        for d in diagnostics:
            print(f"{d.file}:{d.line}:{d.col}: {d.severity}[{d.rule}]: {d.message}")
    return int(summary["errors"] > 0 or (args.strict and summary["warnings"] > 0))


if __name__ == "__main__":
    sys.exit(main())
