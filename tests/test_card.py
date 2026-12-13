"""Run: python -m unittest discover -s tests"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
import hf  # noqa: E402

BARTOWSKI = """---
quantized_by: bartowski
pipeline_tag: text-generation
base_model: Qwen/Qwen2.5-7B-Instruct
license: apache-2.0
---

## Llamacpp imatrix Quantizations of Qwen2.5-7B-Instruct

Using <a href="https://github.com/ggerganov/llama.cpp/">llama.cpp</a> release <a href="https://github.com/ggerganov/llama.cpp/releases/tag/b3772">b3772</a> for quantization.

Original model: https://huggingface.co/Qwen/Qwen2.5-7B-Instruct

All quants made using imatrix option with dataset from [here](https://gist.github.com/x)

## Prompt format

```
<|im_start|>system
{system_prompt}<|im_end|>
```

| Filename | Quant type | File Size |
| -------- | ---------- | --------- |
| [Qwen2.5-7B-Instruct-Q8_0.gguf](https://x) | Q8_0 | 8.10GB |
"""

ORIGINAL = """---
license: apache-2.0
language:
- en
---
<div align="center">
<img src="logo.png" width="300"/>
</div>

[![Chat](https://img.shields.io/badge/chat-x-blue)](https://chat.example.com)

# Qwen2.5-7B-Instruct

## Introduction

Qwen2.5 is the latest series of **Qwen** large language models. For Qwen2.5, we release a number of base language models and instruction-tuned language models ranging from 0.5 to 72 billion parameters.

- Significantly **more knowledge** and greatly improved capabilities in coding and mathematics.
- Long-context support up to 128K tokens and can generate up to 8K tokens.

## Quickstart

```python
from transformers import AutoModelForCausalLM
```
"""


class CardTests(unittest.TestCase):
    def test_clean(self):
        md = hf.clean_card(ORIGINAL)
        self.assertNotIn("license:", md)
        self.assertNotIn("<img", md)
        self.assertNotIn("shields.io", md)
        self.assertIn("# Qwen2.5-7B-Instruct", md)

    def test_summary_original(self):
        s = hf.summarize(hf.clean_card(ORIGINAL))
        self.assertTrue(s.startswith("Qwen2.5 is the latest series of Qwen large language models."), s)
        self.assertNotIn("**", s)
        self.assertNotIn("from transformers", s)

    def test_summary_quant_card_is_empty_or_short(self):
        s = hf.summarize(hf.clean_card(BARTOWSKI))
        self.assertNotIn("im_start", s)
        self.assertNotIn("Filename", s)
        self.assertNotIn("Using llama.cpp", s)

    def test_compat(self):
        c = hf.compatibility("safetensors", {"tags": ["custom_code"], "config": {"architectures": ["ZayaForCausalLM"]}})
        self.assertIn("vLLM", c["works_with"])
        self.assertEqual(c["architecture"], "ZayaForCausalLM")
        self.assertTrue(any("custom code" in n for n in c["notes"]))
        self.assertIn("Ollama", hf.compatibility("gguf", {})["works_with"])
        self.assertIn("ComfyUI", hf.compatibility("safetensors", {"library_name": "diffusers"})["works_with"])


if __name__ == "__main__":
    unittest.main()
