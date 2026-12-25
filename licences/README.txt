Licence texts that travel with Clips Kitty
==========================================

Clips Kitty itself is Apache-2.0: see LICENSE and NOTICE beside this folder.
NOTICE names every part under another licence. Clips Kitty Editor
(resources/editor) is a separate program under AGPL-3.0-or-later, with its
own licence files.

This folder holds the full licence texts of the parts whose licences ask for
their text to travel with every copy. Each file is the project's own licence
file, copied unchanged from its repository.

  MIT-reframe-helpers.txt  two helper functions, in kitty_editor/reframe.py and video/two_people.py
  MIT-TalkNet-ASD.txt      TalkNet-ASD, github.com/TaoRuijie/TalkNet-ASD
                           (LICENSE.md): the active-speaker model code in
                           third_party/talknet/ and its released weights
                           (pretrain_TalkSet.model)
  MIT-PANNs.txt            PANNs, github.com/qiuqiangkong/audioset_tagging_cnn
                           (LICENSE.MIT): the MobileNetV1 network adapted in
                           analysis/panns.py
  MIT-openai-whisper.txt   openai-whisper, github.com/openai/whisper (LICENSE):
                           the decoding rules and word-timing steps (median
                           filter, DTW) ported in transcription/dml_whisper.py
  MIT-pyannote.txt         pyannote.audio, github.com/pyannote/pyannote-audio
                           (LICENSE): the segmentation-3.0 model behind the
                           second speaker's caption colour
  MIT-HarfBuzz.txt         HarfBuzz, github.com/harfbuzz/harfbuzz (COPYING, the
                           "Old MIT" licence): the text shaping library built
                           into uharfbuzz (HarfBuzz 15.0.0 in uharfbuzz 0.57.0)
  MIT-libtashkeel.txt      libtashkeel, github.com/mush42/libtashkeel (LICENSE):
                           the Arabic vowel-mark model inside piper-tts
                           (piper/tashkeel, the same model file)
  Apache-2.0-Kokoro.txt    Kokoro, github.com/hexgrad/kokoro (LICENSE): the
                           Kokoro-82M model and voice pack of the built-in voice
  Ollama-parts.txt         the parts inside the bundled Ollama runtime: llama.cpp
                           and ggml, LLVM's runtime libraries, winpthreads, Go,
                           NVIDIA's CUDA libraries and Microsoft's Visual C++
                           runtime. The list is Clips Kitty's own; the texts are
                           the projects' licence files, unchanged
  Icons-NOTICE.md          Material Icons (Apache-2.0) and Lucide (ISC), copied
                           from third_party/icons/NOTICE.md
  Microsoft-DirectML-LICENSE.txt
                           Microsoft's licence terms for DirectML
                           (DirectML.dll 1.15.4, inside the onnxruntime-directml
                           package in resources/backend/_internal/onnxruntime/
                           capi): the graphics path for AMD, Intel and NVIDIA
                           cards. Copied unchanged from the Microsoft.AI.DirectML
                           1.15.4 package (nuget.org), the version of that DLL.
                           Redistributable inside Windows applications; not
                           open source

python/ holds the licences of eight bundled Python packages whose installed
copies carry no licence file:

  python/ctranslate2-MIT.txt       github.com/OpenNMT/CTranslate2 (LICENSE)
  python/onnxruntime-MIT.txt       github.com/microsoft/onnxruntime (LICENSE,
                                   as the onnxruntime wheel ships it)
  python/rapidocr-Apache-2.0.txt   github.com/RapidAI/RapidOCR (LICENSE)
  python/espeakng-loader-MIT.txt   github.com/thewh1teagle/espeakng-loader
                                   (MIT). The eSpeak NG library inside it is
                                   GPL-3.0: see NOTICE
  python/flatbuffers-Apache-2.0.txt
                                   github.com/google/flatbuffers (Apache-2.0,
                                   copyright line from the package's sources)
  python/nvidia-ml-py-BSD-3-Clause.txt
                                   nvidia-ml-py (pynvml): the BSD licence at
                                   the top of the package's own pynvml.py
  python/python_speech_features-MIT.txt
                                   github.com/jameslyons/python_speech_features
                                   (MIT, as its metadata names it)
  python/tokenizers-Apache-2.0.txt github.com/huggingface/tokenizers
                                   (Apache-2.0)

Every bundled Python package's licence is in THIRD-PARTY-LICENSES.txt, which
the build writes from the packages' own metadata. In an installed copy it is
in resources/backend/_internal/, beside the engine those packages are part of.

The animations carry their own folders under resources/, with their notices
beside them, and one text here:

  Apache-2.0-HyperFrames.txt
                           HyperFrames, github.com/heygen-com/hyperframes
                           (Apache-2.0; their npm package ships no LICENSE
                           file, so this is the standard Apache-2.0 text).
                           resources/hyperframes/ also holds
                           NOTICE-HYPERFRAMES.txt, THIRD-PARTY-NPM.txt (every
                           npm package and its licence file) and
                           chrome/LICENSE.headless_shell (Chromium's licence
                           and credits)
  resources/node/LICENSE   Node.js's own LICENSE file (MIT, and the licences
                           of everything built into node.exe)
  sharp-libvips-1.3.4-THIRD-PARTY-NOTICES.md
                           the licences of the libraries built into libvips
                           (libvips-42.dll, inside sharp; 8.18.8 with sharp
                           0.35.6, the same table), as sharp-libvips 1.3.4
                           publishes them
                           (github.com/lovell/sharp-libvips, tag v1.3.4,
                           THIRD-PARTY-NOTICES.md, unchanged)

GSAP 3.14.2 and 3.15.0, inside HyperFrames' own package, are under the GSAP
Standard License (https://gsap.com/standard-license): free, including
commercially, but not open source. GSAP ships no licence file; each file's
header names the terms, and NOTICE ("Animations") and
resources/hyperframes/THIRD-PARTY-NPM.txt name every file.

Four MIT npm packages HyperFrames installs ship no licence file of their
own; their MIT text, with the copyright holder their package names, is here:

  MIT-esbuild.txt          @esbuild/win32-x64 (esbuild.exe), github.com/evanw/esbuild
                           (LICENSE.md, as the esbuild package beside it ships it)
  MIT-brotli.txt           brotli, github.com/devongovett/brotli.js
  MIT-dfa.txt              dfa, github.com/devongovett/dfa
  MIT-fontkit.txt          fontkit, github.com/foliojs/fontkit

The GNU licences, as the Free Software Foundation publishes them
(gnu.org/licenses/lgpl-3.0.txt and gpl-3.0.txt, unchanged):

  LGPL-3.0.txt             the GNU Lesser General Public License, version 3:
                           libvips (libvips-42.dll, libvips-cpp-8.18.8.dll in
                           resources/hyperframes/node_modules/@img/
                           sharp-win32-x64/lib) and the FFmpeg DLLs of Clips
                           Kitty Editor (resources/editor) are under it
  GPL-3.0.txt              the GNU General Public License, version 3, which
                           the LGPL-3.0 builds on and which must travel with
                           it; Slint, the editor's interface toolkit, is under
                           GPL-3.0-only (see NOTICE)
