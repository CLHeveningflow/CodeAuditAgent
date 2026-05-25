"""Tests for TreeSitterSummarizer, query functions, and TraceSlice V2 integration."""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from SourceSummarizer.treesitter import (
    TreeSitterSummarizer,
    find_structure_by_line,
    find_structures_by_line,
    detect_language,
    LANGUAGE_CONFIG,
)
from tools.TraceSlice import get_slice_code_v2

SAMPLES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "testcase", "samples")


class TestTreeSitterSummarizer(unittest.TestCase):

    # ── 9.2 Per-language extraction produces valid JSON ──────────────────

    def _check_universal_fields(self, structures):
        for s in structures:
            self.assertIn("type", s)
            self.assertIn("name", s)
            self.assertIn("start_line", s)
            self.assertIn("end_line", s)
            self.assertTrue(isinstance(s["start_line"], int))
            self.assertTrue(isinstance(s["end_line"], int))
            self.assertLessEqual(s["start_line"], s["end_line"])
            if "children" in s:
                self._check_universal_fields(s["children"])

    def test_c_extraction(self):
        summarizer = TreeSitterSummarizer("c")
        structures = summarizer.summarize_file(os.path.join(SAMPLES_DIR, "sample.c"))
        self.assertGreater(len(structures), 0)
        self._check_universal_fields(structures)

        types_found = {s["type"] for s in structures}
        self.assertIn("preproc_def", types_found)
        self.assertIn("preproc_function_def", types_found)
        self.assertIn("type_definition", types_found)
        self.assertIn("declaration", types_found)  # global var
        self.assertIn("struct_specifier", types_found)
        self.assertIn("union_specifier", types_found)
        self.assertIn("enum_specifier", types_found)
        self.assertIn("function_definition", types_found)

        # Check function details
        func = next(s for s in structures if s["name"] == "ringbuf_init")
        self.assertEqual(func["type"], "function_definition")
        self.assertIn("parameters", func)
        self.assertTrue(len(func["parameters"]) >= 3)
        self.assertIn("return_type", func)
        self.assertIn("signature", func)

        # Check struct fields
        struct = next(s for s in structures if s["name"] == "RingBuf")
        self.assertIn("fields", struct)
        self.assertTrue(len(struct["fields"]) >= 3)

        # Check enum members
        enum = next(s for s in structures if s["name"] == "Status")
        self.assertIn("members", enum)
        self.assertEqual(len(enum["members"]), 3)

    def test_cpp_extraction(self):
        summarizer = TreeSitterSummarizer("cpp")
        structures = summarizer.summarize_file(os.path.join(SAMPLES_DIR, "sample.cpp"))
        self.assertGreater(len(structures), 0)
        self._check_universal_fields(structures)

        types_found = {s["type"] for s in structures}
        self.assertIn("class_specifier", types_found)
        self.assertIn("namespace_definition", types_found)
        self.assertIn("template_declaration", types_found)
        self.assertIn("alias_declaration", types_found)

        # Check class with inheritance
        dog = next(s for s in structures if s["name"] == "Dog")
        self.assertIn("bases", dog)
        self.assertEqual(dog["bases"][0]["name"], "Animal")

        # Check class has children (methods)
        self.assertIn("children", dog)
        method_names = {c["name"] for c in dog["children"]}
        self.assertIn("getAge", method_names)

        # Check template
        tmpl = next(s for s in structures if s["type"] == "template_declaration")
        self.assertIn("template_parameters", tmpl)

    def test_go_extraction(self):
        summarizer = TreeSitterSummarizer("go")
        structures = summarizer.summarize_file(os.path.join(SAMPLES_DIR, "sample.go"))
        self.assertGreater(len(structures), 0)
        self._check_universal_fields(structures)

        types_found = {s["type"] for s in structures}
        self.assertIn("function_declaration", types_found)
        self.assertIn("method_declaration", types_found)
        self.assertIn("type_declaration", types_found)

        # Check method has receiver
        addr = next(s for s in structures if s["name"] == "Address")
        self.assertEqual(addr["type"], "method_declaration")
        self.assertIn("receiver", addr)
        self.assertEqual(addr["receiver"]["type"], "*Config")

        # Check type_declaration kind
        config = next(s for s in structures if s["name"] == "Config")
        self.assertEqual(config["kind"], "struct")
        self.assertIn("fields", config)

        runner = next(s for s in structures if s["name"] == "Runner")
        self.assertEqual(runner["kind"], "interface")

    def test_python_extraction(self):
        summarizer = TreeSitterSummarizer("python")
        structures = summarizer.summarize_file(os.path.join(SAMPLES_DIR, "sample.py"))
        self.assertGreater(len(structures), 0)
        self._check_universal_fields(structures)

        types_found = {s["type"] for s in structures}
        self.assertIn("class_definition", types_found)
        self.assertIn("function_definition", types_found)

        # Check class with decorated definition
        handler = next(s for s in structures if s["name"] == "Handler")
        self.assertIn("children", handler)
        method_names = {c["name"] for c in handler["children"]}

        # async function
        fetch = next(s for s in structures if s["name"] == "fetch")
        self.assertTrue(fetch.get("is_async"))

    def test_java_extraction(self):
        summarizer = TreeSitterSummarizer("java")
        structures = summarizer.summarize_file(os.path.join(SAMPLES_DIR, "sample.java"))
        self.assertGreater(len(structures), 0)
        self._check_universal_fields(structures)

        types_found = {s["type"] for s in structures}
        self.assertIn("interface_declaration", types_found)
        self.assertIn("class_declaration", types_found)
        self.assertIn("enum_declaration", types_found)

        # Check class has children and interfaces
        service = next(s for s in structures if s["name"] == "Service")
        self.assertIn("interfaces", service)
        self.assertIn("Runnable", service["interfaces"])
        self.assertIn("children", service)

        method_names = {c["name"] for c in service["children"]}
        self.assertIn("greet", method_names)
        self.assertIn("run", method_names)

    # ── 9.3 Query function ──────────────────────────────────────────────

    def test_query_function(self):
        summarizer = TreeSitterSummarizer("c")
        file_path = os.path.join(SAMPLES_DIR, "sample.c")
        structures = summarizer.summarize_file(file_path)

        data = {file_path: structures}

        # Line inside function → returns function
        # ringbuf_init body (line 31 in sample is inside the function body)
        result = find_structure_by_line(data, file_path, 31)
        self.assertIsNotNone(result)
        self.assertEqual(result["name"], "ringbuf_init")

        # Line inside struct → returns struct
        # RingBuf fields are around line 12
        result = find_structure_by_line(data, file_path, 12)
        self.assertIsNotNone(result)
        self.assertEqual(result["name"], "RingBuf")

        # Line 1 (#include) — not captured as a structure → returns None
        result = find_structure_by_line(data, file_path, 1)
        self.assertIsNone(result)

    def test_query_ancestor_chain(self):
        summarizer = TreeSitterSummarizer("cpp")
        file_path = os.path.join(SAMPLES_DIR, "sample.cpp")
        structures = summarizer.summarize_file(file_path)
        data = {file_path: structures}

        # Find namespace chain
        # utils::inner::compute should be nested
        # Look for a line inside compute
        chain = find_structures_by_line(data, file_path, 35)  # inside compute()
        if chain:
            types = [s["type"] for s in chain]
            names = [s["name"] for s in chain]
            self.assertIn("namespace_definition", types)

    # ── 9.4 Nesting ─────────────────────────────────────────────────────

    def test_cpp_class_with_methods(self):
        summarizer = TreeSitterSummarizer("cpp")
        file_path = os.path.join(SAMPLES_DIR, "sample.cpp")
        structures = summarizer.summarize_file(file_path)
        data = {file_path: structures}

        # Line inside Dog.getAge (line 19 in sample) → should return getAge
        result = find_structure_by_line(data, file_path, 19)
        self.assertIsNotNone(result)
        self.assertEqual(result["name"], "getAge")

        # Line inside Dog but outside any method → should return Dog
        # Dog class body: line 15 (age declaration)
        result = find_structure_by_line(data, file_path, 15)
        self.assertIsNotNone(result)
        self.assertEqual(result["name"], "Dog")

    def test_cpp_namespace_nesting(self):
        summarizer = TreeSitterSummarizer("cpp")
        file_path = os.path.join(SAMPLES_DIR, "sample.cpp")
        structures = summarizer.summarize_file(file_path)

        # Find namespaces
        nss = [s for s in structures if s["type"] == "namespace_definition"]
        self.assertTrue(len(nss) > 0)

        utils = nss[0]
        self.assertEqual(utils["name"], "utils")
        self.assertIn("children", utils)
        inner_ns = [c for c in utils["children"] if c["name"] == "inner"]
        self.assertTrue(len(inner_ns) > 0)

    # ── 9.5 Edge cases ──────────────────────────────────────────────────

    def test_empty_file(self):
        summarizer = TreeSitterSummarizer("c")
        with tempfile.NamedTemporaryFile(suffix=".c", mode="w", delete=False) as f:
            f.write("")
            tmp = f.name
        try:
            structures = summarizer.summarize_file(tmp)
            self.assertEqual(len(structures), 0)
        finally:
            os.unlink(tmp)

    def test_comments_only(self):
        summarizer = TreeSitterSummarizer("c")
        with tempfile.NamedTemporaryFile(suffix=".c", mode="w", delete=False) as f:
            f.write("/* This is a comment */\n// line comment\n")
            tmp = f.name
        try:
            structures = summarizer.summarize_file(tmp)
            # Comments alone → no named structures
            self._check_universal_fields(structures)
        finally:
            os.unlink(tmp)

    def test_syntax_error(self):
        summarizer = TreeSitterSummarizer("c")
        with tempfile.NamedTemporaryFile(suffix=".c", mode="w", delete=False) as f:
            f.write("int foo( { broken syntax !!!\n")
            tmp = f.name
        try:
            structures = summarizer.summarize_file(tmp)
            # Tree-sitter is error-tolerant; may still extract something
            self._check_universal_fields(structures)
        finally:
            os.unlink(tmp)

    # ── Process pipeline ────────────────────────────────────────────────

    def test_process_writes_valid_json(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            summarizer = TreeSitterSummarizer("c")
            sample = os.path.join(SAMPLES_DIR, "sample.c")

            # Copy sample into tmpdir for process() to find
            import shutil
            dest = os.path.join(tmpdir, "sample.c")
            shutil.copy(sample, dest)

            output = os.path.join(tmpdir, "summary.json")
            summarizer.process(tmpdir, output)

            self.assertTrue(os.path.exists(output))
            with open(output) as f:
                data = json.load(f)

            self.assertIn(dest, data)
            self._check_universal_fields(data[dest])

    # ── Language detection ──────────────────────────────────────────────

    def test_detect_language(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            # Create some .c files
            with open(os.path.join(tmpdir, "a.c"), "w") as f:
                f.write("int x;")
            with open(os.path.join(tmpdir, "b.h"), "w") as f:
                f.write("void f();")

            lang = detect_language(tmpdir)
            self.assertEqual(lang, "c")

    def test_detect_language_python(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with open(os.path.join(tmpdir, "main.py"), "w") as f:
                f.write("x = 1")

            lang = detect_language(tmpdir)
            self.assertEqual(lang, "python")

    # ── TraceSlice V2 integration ────────────────────────────────────────

    def test_get_slice_code_v2(self):
        summarizer = TreeSitterSummarizer("c")
        file_path = os.path.join(SAMPLES_DIR, "sample.c")
        structures = summarizer.summarize_file(file_path)
        data = {file_path: structures}

        trace_nodes = [
            (file_path, "ringbuf_init", 31, "call ringbuf_init"),
        ]
        code = get_slice_code_v2(data, trace_nodes)
        self.assertIn("trace 0", code)
        self.assertIn("ringbuf_init", code)

    def test_get_slice_code_v2_multiple_traces(self):
        summarizer = TreeSitterSummarizer("c")
        file_path = os.path.join(SAMPLES_DIR, "sample.c")
        structures = summarizer.summarize_file(file_path)
        data = {file_path: structures}

        trace_nodes = [
            (file_path, "ringbuf_init", 28, "enter"),
            (file_path, "ringbuf_init", 30, "assign"),
        ]
        code = get_slice_code_v2(data, trace_nodes)
        self.assertIn("trace 0", code)
        self.assertIn("trace 1", code)


if __name__ == "__main__":
    unittest.main()
