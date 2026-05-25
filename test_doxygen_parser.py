import unittest
from SourceSummarizer.doxygen import DoxygenParser

class TestDoxygenParser(unittest.TestCase):
    def test_parse_text(self):
        parser = DoxygenParser("dummy_path")
        text = """
/abs/path/to/file.c:
  file.c:
    defines:
      my_func(int):
        type: "function"
        line: "10"
        uses:
          other_func:
            type: "function"
      MY_MACRO:
        type: "macro"
        line: "5"
"""
        # The parser expects no empty lines at start usually, but let's see.
        # My implementation splits by \n.
        result = parser.parse_text(text.strip())
        
        self.assertIn("/abs/path/to/file.c", result)
        file_data = result["/abs/path/to/file.c"]["file.c"]["defines"]
        self.assertIn("my_func(int)", file_data)
        self.assertEqual(file_data["my_func(int)"]["type"], "function")
        self.assertIn("MY_MACRO", file_data)

    def test_merge_data(self):
        parser = DoxygenParser("dummy")
        
        main_data = {
            "/path/file.c": {
                "file.c": {
                    "defines": {
                        "func1": {"type": "function"}
                    }
                }
            }
        }
        
        supp_data = {
            "/path/file.c": {
                "file.c": {
                    "defines": {
                        "func1": {"type": "function", "extra": "info"}, # Should NOT overwrite
                        "macro1": {"type": "macro"} # Should be added
                    }
                }
            }
        }
        
        merged = parser.merge_data(main_data, supp_data)
        defines = merged["/path/file.c"]["file.c"]["defines"]
        
        self.assertIn("func1", defines)
        self.assertNotIn("extra", defines["func1"]) # verify no overwrite
        self.assertIn("macro1", defines)

if __name__ == '__main__':
    unittest.main()
