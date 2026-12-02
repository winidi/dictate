# Third-party licenses

Brepper itself is under the GNU Affero General Public License 3.0 or later
(see LICENSE). It builds on the work of others, named here.

## Speech recognition model: Parakeet (primeLine)

Brepper downloads the speech recognition model
[flozen1981/parakeet-primeline-onnx](https://huggingface.co/flozen1981/parakeet-primeline-onnx),
an ONNX conversion of [primeline/parakeet-primeline](https://huggingface.co/primeline/parakeet-primeline)
by primeLine AI, a German fine-tune of NVIDIA's Parakeet TDT. All three are
licensed under [Creative Commons Attribution 4.0 International (CC BY 4.0)](https://creativecommons.org/licenses/by/4.0/).
The model is used as published; Brepper does not change it.

## Written-text model: Gemma 4 (optional)

The optional local model for written text is Google's Gemma 4
([google/gemma-4-E2B-it-qat-q4_0-gguf](https://huggingface.co/google/gemma-4-E2B-it-qat-q4_0-gguf)
and the sizes next to it, or the GGUF builds of [ggml-org](https://huggingface.co/ggml-org)),
downloaded only when the user asks for it, under the
[Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0).

## Programs and libraries in the installers

| Part | License |
|---|---|
| [PyQt6](https://www.riverbankcomputing.com/software/pyqt/) (windows and the circle) | GPL v3 |
| [Qt 6](https://www.qt.io/) | LGPL v3 |
| [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) (runs the speech model) | Apache 2.0 |
| [ONNX Runtime](https://github.com/microsoft/onnxruntime) | MIT |
| [llama.cpp](https://github.com/ggml-org/llama.cpp) (llama-server, downloaded for the optional local model) | MIT |
| [Tailscale](https://github.com/tailscale/tailscale) (`dictate-net`, the built-in private network) | BSD 3-Clause |
| [pypdfium2](https://github.com/pypdfium2-team/pypdfium2) / PDFium | Apache 2.0 / BSD 3-Clause |
| [NumPy](https://numpy.org/) | BSD 3-Clause |
| [pynput](https://github.com/moses-palmer/pynput) | LGPL v3 |
| [Space Grotesk](https://github.com/floriankarsten/space-grotesk) (heading font) | SIL Open Font License 1.1 (fonts/OFL.txt) |

Each keeps its own license; its full text comes with the package it is
installed from.

## Kando

Parts of `wm.py` are adapted from [Kando](https://github.com/kando-menu/kando),
the cross-platform pie menu: the choice of the desktop backend from the
platform and the session (`src/main/backends/index.ts`). Only source code is
adapted; none of Kando's icons, themes, fonts or sounds are used.

```
MIT License

Copyright (c) Simon Schneegans <code@simonschneegans.de>

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation files (the "Software"), to deal in the Software without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
```
