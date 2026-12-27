# ezt-lint

Zero-dependency static analyzer and linter for [EZT (EaZy Templating)](https://github.com/gstein/ezt) templates and ASF Pelican `.ezmd` files.

## Features

- **Syntax & block validation**: Detects unclosed blocks, unmatched `[else]`/`[end]`, invalid argument counts, invalid `[format]` specifiers, invalid `[if-index]` predicates, unclosed quotes/comments, and malformed directives with `file:line:col` diagnostics.
- **Scope-aware reference extraction (`refs`)**: Extracts external root variables, dotted attribute paths, Pelican `[{ ... }]` metadata paths, `[define]` bindings, and static `[include]` targets while tracking `[for]` loop variables and `[define]` scopes.
- **Data contract validation (`--data` / `--vars`)**: Catches missing keys before runtime, including ASF Pelican `.ezmd` `[{ ... }]` fallbacks that otherwise surface as `ezt.UnknownReference` at build time.
- **Template hygiene rules**: Flags unescaped Markdown links in `.ezmd` files (`[text](url)` instead of `[[]text](url)`), unused `[define]` blocks, redundant nested `[format]` directives, missing/cyclic static includes (`--follow-includes`), and unescaped HTML interpolations under `raw` base format.

## Installation & Usage

Requires Python 3.10+ with no third-party runtime dependencies.

Run directly with `uvx`:

```bash
uvx --from git+https://github.com/tisonkun/ezt-lint ezt-lint check path/to/templates/
```

Or install locally:

```bash
pip install git+https://github.com/tisonkun/ezt-lint
```

### Check templates

```bash
# Check files or directories (supports .ezt and .ezmd)
ezt-lint check templates/

# Validate against a JSON data fixture and follow static [include "..."] directives
ezt-lint check content/leadership.ezmd --data data.json --follow-includes

# Enforce HTML base format (e.g., ASFQuart apps rendering with FORMAT_HTML) and treat warnings as errors
ezt-lint check templates/ --base-format html --strict

# Machine-readable JSON output
ezt-lint check templates/ --json
```

### Extract referenced variables

```bash
ezt-lint refs templates/ --follow-includes
ezt-lint refs content/leadership.ezmd --json
```

### pre-commit

```yaml
repos:
  - repo: https://github.com/tisonkun/ezt-lint
    rev: main
    hooks:
      - id: ezt-lint
```

## Diagnostic Rules

| Rule | Default Severity | Description |
| :--- | :--- | :--- |
| `unclosed-block` | error | Block directive (`for`, `if-any`, `if-index`, `is`, `define`, `format`) missing a matching `[end]` |
| `unmatched-end` | error | `[end]` without an open block |
| `unmatched-else` | error | `[else]` outside a conditional block or duplicated |
| `arg-count` | error | Directive called with the wrong number of arguments |
| `invalid-if-index` | error | `[if-index]` referencing an inactive loop variable or invalid predicate |
| `invalid-define` | error | `[define]` name is quoted or contains dots |
| `bad-format-constant` / `unknown-format` | error | `[format]` argument is unquoted or contains an unknown format name |
| `unclosed-quote` / `unclosed-comment` / `malformed-directive` | error | Lexical or syntax error inside a directive or comment |
| `missing-include` / `include-cycle` | error | Static `[include]` / `[insertfile]` target missing or recursive (with `--follow-includes`) |
| `unknown-reference` / `need-sequence` | error | Reference cannot be resolved against `--data` / `--vars`, or `[for]` target is not a sequence |
| `ezmd-unescaped-link` | warning | Markdown link in `.ezmd` whose opening `[` is not escaped with `[[]` |
| `unused-define` | warning | `[define]` variable is never referenced |
| `redundant-format` | warning | Nested `[format]` matches the currently active format |
| `raw-html-output` | info | Variable interpolated into HTML under `raw` base format without escaping |

## License

Licensed under the [Apache License, Version 2.0](LICENSE).
