"""Run: python -m unittest discover -s tests"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
import ollama  # noqa: E402


class OllamaTests(unittest.TestCase):
    def test_names(self):
        self.assertEqual(ollama.suggest_name("bartowski/Qwen2.5-7B-Instruct-GGUF", "Q4_K_M"), "qwen2.5-7b-instruct:q4_k_m")
        self.assertEqual(ollama.suggest_name("unsloth/gemma-3-12b-it-GGUF", "UD-Q4_K_XL"), "gemma-3-12b-it:ud-q4_k_xl")
        self.assertEqual(ollama.suggest_name("a/Qwen4-35B-A3B-GGUF", "Q8_0", "Qwen4-35B-A3B-Uncensored-LoRA.gguf"),
                         "qwen4-35b-a3b:q8_0-uncensored-lora")

    def test_groups_and_modelfile(self):
        files = [
            {"path": "m-Q4_K_M.gguf", "size": 10},
            {"path": "Q8_0/m-Q8_0-00001-of-00002.gguf", "size": 10},
            {"path": "Q8_0/m-Q8_0-00002-of-00002.gguf", "size": 5},
            {"path": "mmproj-m-f16.gguf", "size": 1},
            {"path": "m-Uncensored-LoRA.gguf", "size": 1},
            {"path": "README.md", "size": 1},
        ]
        groups, mmproj, loras = ollama.gguf_groups(files)
        self.assertEqual([g["quant"] for g in groups], ["Q4_K_M", "Q8_0"])
        self.assertEqual(groups[1]["size"], 15)
        self.assertEqual(mmproj, ["mmproj-m-f16.gguf"])
        self.assertEqual(loras, ["m-Uncensored-LoRA.gguf"])
        mf = ollama.modelfile_text("a/m-GGUF", groups[1], adapter=loras[0], num_ctx=8192, system="Hi")
        self.assertIn("FROM ./Q8_0/m-Q8_0-*.gguf", mf)
        self.assertIn("ADAPTER ./m-Uncensored-LoRA.gguf", mf)
        self.assertIn("PARAMETER num_ctx 8192", mf)
        self.assertIn('SYSTEM """Hi"""', mf)
        self.assertIn("FROM ./m-Q4_K_M.gguf", ollama.modelfile_text("a/m-GGUF", groups[0]))


if __name__ == "__main__":
    unittest.main()
