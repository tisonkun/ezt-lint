import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from ezt_lint import analyze_file, analyze_text, main


def _rules(text, **options):
    return [d.rule for d in analyze_text(text, **options).diagnostics]


class SyntaxTests(unittest.TestCase):
    def test_opening_positions_across_comments_and_crlf(self):
        text = 'start\r\n[# multi\nline]  [for items]\r\n[if-any items.title]'
        result = analyze_text(text)
        self.assertEqual(
            sorted((d.rule, d.line, d.col) for d in result.diagnostics),
            [("unclosed-block", 3, 8), ("unclosed-block", 4, 1)],
        )
        self.assertEqual([(r.line, r.col) for r in result.references], [(3, 8), (4, 1)])

    def test_unmatched_controls(self):
        self.assertEqual(_rules("[end]"), ["unmatched-end"])
        for text in ("[else]", "[for items][else][end]", "[define x][else][end][x]",
                     '[format "js"][else][end]', "[if-any a][else][else][end]"):
            with self.subTest(text=text):
                self.assertEqual(_rules(text), ["unmatched-else"])
        self.assertEqual(_rules('[is a "b"][if-any a b][else][end][else][end]'), [])

    def test_argument_counts(self):
        for directive in (
            "for", "for a b", "is", "is a", "is a b c", "if-index a", "if-index a odd b",
            "if-any", "define", "define a b", "format", 'format "js" "html"',
        ):
            with self.subTest(directive=directive):
                self.assertEqual(_rules(f"[{directive}][end]"), ["arg-count"])
        for directive in (
            "end x", "else x", "insertfile", "insertfile a b", "include", "include path arg",
        ):
            with self.subTest(directive=directive):
                self.assertEqual(_rules(f"[{directive}]"), ["arg-count"])
        self.assertEqual(_rules('[if-any a b c][include file][include "file" x y][end]'), [])

    def test_block_balance_after_arg_count_error(self):
        self.assertEqual(_rules('[is state "open" "extra"]a[else]b[end]'), ["arg-count"])
        result = analyze_text('[for items][is state "open" "extra"]oops[end]')
        self.assertEqual(
            [(d.rule, d.col) for d in result.diagnostics],
            [("arg-count", 12), ("unclosed-block", 1)],
        )
        self.assertEqual(_rules("[for a b][x][end]"), ["arg-count"])
        self.assertEqual(_rules('[format "js" "html"][x][end]'), ["arg-count"])

    def test_block_arguments(self):
        for directive, rule in (
            ("format fmt", "bad-format-constant"), ('format ""', "unknown-format"),
            ('format "html,bogus"', "unknown-format"), ('format "html,"', "unknown-format"),
            ("define a.b", "invalid-define"), ('define "a"', "invalid-define"),
            ("if-index x first", "invalid-if-index"),
        ):
            with self.subTest(directive=directive):
                self.assertEqual(_rules(f"[{directive}][end]"), [rule])

    def test_index_uses_enclosing_loop(self):
        text = ("[for rows][for rows.cells][if-index rows last][else][end]"
                "[if-index rows.cells 2][end][end][if-index rows bad][end]"
                "[end][if-index rows odd][end]")
        self.assertEqual(_rules(text), ["invalid-if-index", "invalid-if-index"])

    def test_text_gaps(self):
        for text, rule in (
            ('["unfinished]', "unclosed-quote"), ('[is x "oops\n[end]', "unclosed-quote"),
            ('[include "path', "unclosed-quote"), ("[# unfinished\nmore", "unclosed-comment"),
            ("[for\titems]", "malformed-directive"), ("[if-any a, b]", "malformed-directive"),
            ("[is a == b]", "malformed-directive"),
        ):
            with self.subTest(text=text):
                d = analyze_text("a\n  " + text).diagnostics[0]
                self.assertEqual((d.rule, d.line, d.col, d.severity), (rule, 2, 3, "error"))
        result = analyze_text(r'[0] [{key}] [[]for x] [# comment] ["a\"b"] [for-sale]')
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(result.root_vars, ["for-sale"])


class ScopeTests(unittest.TestCase):
    def test_dotted_loop_source(self):
        result = analyze_text("[for issues.parts][issues.parts.href][end]",
                              data={"issues": {"parts": [{"href": "/"}]}})
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(result.dotted_paths, ["issues", "issues.parts", "issues.parts.href"])

    def test_nested_dotted_loops(self):
        text = ("[for issues][issues.title][for issues.description_parts]"
                "[issues.description_parts.doc_href][end][end]")
        data = {"issues": [{"title": "a", "description_parts": []},
                           {"title": "b", "description_parts": [SimpleNamespace(doc_href="/")]}]}
        result = analyze_text(text, data=data)
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(result.root_vars, ["issues"])
        self.assertEqual(result.dotted_paths, [
            "issues", "issues.description_parts", "issues.description_parts.doc_href", "issues.title",
        ])
        data["issues"][1]["description_parts"].append({})
        self.assertEqual(_rules(text, data=data), ["unknown-reference"])

    def test_define_visibility_and_shadowing(self):
        result = analyze_text("[define foo][foo][end][for foo][foo.title][end][foo]")
        self.assertEqual(result.defines, ["foo"])
        self.assertEqual([r.name for r in result.references], ["foo"])
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(_rules("[define foo]a[end][for foo][foo.title][end]"), [])

    def test_unused_and_redefined(self):
        result = analyze_text("[define foo]one[end]\n[define foo]two[end][foo]\n [define bar][end]")
        self.assertEqual([(d.rule, d.line, d.col) for d in result.diagnostics],
                         [("unused-define", 1, 1), ("unused-define", 3, 2)])

    def test_schema(self):
        self.assertEqual(_rules("[missing][user.email]", data={"user": {}}),
                         ["unknown-reference", "unknown-reference"])
        for scalar in ("abc", 42, 3.5, True):
            with self.subTest(scalar=scalar):
                self.assertEqual(_rules("[for x][x.title][end]", data={"x": scalar}), ["need-sequence"])
        self.assertEqual(_rules("[for x][x.title][end]", data={"x": []}), [])
        self.assertEqual(_rules("[user.name] [{ ci[team] }] [missing]", ezmd=True, allowed_vars={"user"}),
                         ["unknown-reference", "unknown-reference"])


class EzmdTests(unittest.TestCase):
    def test_multiline_interpolation_positions(self):
        result = analyze_text("  [{\n ci[team]\n}] [title]", ezmd=True)
        self.assertEqual([(r.name, r.line, r.col) for r in result.references],
                         [("ci[team]", 1, 3), ("title", 3, 4)])

    def test_www_site_812(self):
        text = ("Title: [ignored]\nDate: today\n\n"
                "[{ ci[responsibleai][roster] }]\n[for projects][projects.name][end]")
        result = analyze_text(text, "leadership.ezmd", data={"ci": {"rai": {}}, "projects": []})
        self.assertEqual(result.root_vars, ["ci", "projects"])
        self.assertEqual(result.meta_paths, ["ci[responsibleai][roster]"])
        ref = result.references[0]
        self.assertEqual((ref.kind, ref.parts), ("ezmd-meta", ("responsibleai", "roster")))
        error, = result.diagnostics
        self.assertEqual((error.rule, error.line, error.col), ("unknown-reference", 4, 1))
        self.assertIn("responsibleai", error.message)
        self.assertIn("ezt.UnknownReference", error.message)

    def test_metadata_in_comments_and_links(self):
        text = "<!-- [{featured_projs[0].logo}] --> [{ ci[for] }](/team)"
        data = {"featured_projs": [{"logo": "x"}], "ci": {"for": "team"}}
        result = analyze_text(text, ezmd=True, data=data)
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(result.references[0].parts, (0, "logo"))
        self.assertEqual(result.dotted_paths, [])
        data["featured_projs"] = []
        self.assertEqual(_rules(text, ezmd=True, data=data), ["unknown-reference"])

    def test_markdown_links(self):
        for link in ("[Treasurer](https://example.org)", "[Legal Affairs](/legal/)",
                     "[foo][bar]", "[a & b](/ab)"):
            with self.subTest(link=link):
                self.assertEqual(_rules(link, ezmd=True), ["ezmd-unescaped-link"])
                self.assertEqual(_rules(link), [])
        for text in ("[[]Treasurer](https://example.org)", "[[]a & b](/ab)",
                     "[if-any x][[][end]Apache [x][if-any x]]([x])[end]",
                     "[{ ci[boardchair][roster] }]"):
            with self.subTest(text=text):
                self.assertEqual(_rules(text, ezmd=True), [])

    def test_format_stack(self):
        self.assertEqual(_rules('[format "html"][format "html"][end][end]'), ["redundant-format"])
        self.assertEqual(_rules('[format "html"][end]', filename="a.ezmd"), ["redundant-format"])
        self.assertEqual(_rules('[format "raw"][end]', filename="a.ezmd"), [])
        self.assertEqual(_rules('[format "raw"][end]', ezmd=True, base_format="raw"), ["redundant-format"])
        self.assertEqual(_rules('[format "js,html"][end]'), [])

    def test_html_output(self):
        text = '<p>["constant"][format "html"][safe][end][value]</p>'
        for filename in ("page.ezt", "page.html", "<text>"):
            with self.subTest(filename=filename):
                d, = analyze_text(text, filename, base_format="raw").diagnostics
                self.assertEqual((d.rule, d.severity, d.col), ("raw-html-output", "info", text.index("[value]") + 1))
                self.assertEqual(_rules("<p>[value]</p>", filename=filename, base_format="html"), [])
        self.assertEqual(_rules('[format "raw"][value][end]', filename="page.ezt", base_format="html"), [])


class FileTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def cli(self, *args):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            code = main(list(map(str, args)))
        return code, out.getvalue()

    def test_include_bindings(self):
        page = self.write("main.ezt", '[for users][include "sub/card.ezt" users site "text"][end]')
        self.write("sub/card.ezt", '[arg0.name] [arg1.url] [arg2] [include "more.ezt" arg0]')
        self.write("sub/more.ezt", "[arg0.email] [extra]")
        self.assertEqual(analyze_file(page).includes, ["sub/card.ezt"])
        result = analyze_file(page, follow_includes=True, base_format="html", data={
            "users": [{"name": "A", "email": "a"}], "site": {"url": "/"}, "extra": 1,
        })
        self.assertEqual(result.diagnostics, [])
        self.assertEqual(result.dotted_paths, ["extra", "site", "site.url", "users", "users.email", "users.name"])
        self.assertEqual(result.includes, ["more.ezt", "sub/card.ezt"])

    def test_include_errors_and_literal_insert(self):
        page = self.write("main.ezt", '[include "other.ezt"][insertfile "raw"][insertfile "missing"]')
        self.write("raw", '[include "main.ezt"][end]')
        self.write("other.ezt", '[include "main.ezt"][include "missing"]')
        self.assertEqual(analyze_file(page).diagnostics, [])
        result = analyze_file(page, follow_includes=True)
        self.assertEqual([(Path(d.file).name, d.rule) for d in result.diagnostics], [
            ("other.ezt", "include-cycle"), ("other.ezt", "missing-include"), ("main.ezt", "missing-include"),
        ])

    def test_check_directory_and_strict(self):
        warn = self.write("sub/page.ezmd", "[foo](/)")
        info = self.write("a.ezt", "[x]")
        self.write("ignored.html", "[end]")
        code, output = self.cli("check", self.root, "--json")
        self.assertEqual(code, 0)
        result = json.loads(output)
        self.assertEqual(result["files"], [str(info), str(warn)])
        self.assertEqual(result["summary"], {"errors": 0, "warnings": 1, "info": 1})
        self.assertEqual(result["diagnostics"][1]["rule"], "ezmd-unescaped-link")
        self.assertEqual(self.cli("check", warn, "--strict")[0], 1)
        self.assertEqual(self.cli("check", info, "--strict")[0], 0)
        self.assertEqual(self.cli("check", info, "--base-format", "html"), (0, ""))

    def test_cli_contracts(self):
        page = self.write("page.ezmd", "[{ ci[responsibleai][roster] }]")
        data = self.write("data.json", '{"ci":{"rai":{}}}')
        code, output = self.cli("check", page, "--data", data)
        self.assertEqual(code, 1)
        self.assertTrue(output.startswith(f"{page}:1:1: error[unknown-reference]: "))
        self.assertEqual(self.cli("check", page, "--vars", "a,ci"), (0, ""))
        self.assertEqual(self.cli("check", page, "--vars", "a,b")[0], 1)
        bad = self.write("bad.json", "{")
        for args in (("check", page, "--data", bad), ("refs", self.root / "missing"), ("check",)):
            with self.subTest(args=args):
                self.assertEqual(self.cli(*args)[0], 2)

    def test_refs(self):
        page = self.write("page.ezmd", '[define x]abc[end][include "child" person] [{ ci[team] }]')
        self.write("child", "[arg0.title] [x]")
        code, output = self.cli("refs", page, "--follow-includes", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output)["files"], [{
            "file": str(page), "root_vars": ["ci", "person"], "dotted_paths": ["person", "person.title"],
            "meta_paths": ["ci[team]"], "defines": ["x"], "includes": ["child"],
        }])
        self.assertIn("person.title", self.cli("refs", page, "--follow-includes")[1])


if __name__ == "__main__":
    unittest.main()
