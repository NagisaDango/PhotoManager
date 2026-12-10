"""Build the pinned Windows LibRaw helper once, independently of PyInstaller."""
from hashlib import sha256
from pathlib import Path
import os
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build"
OUTPUT = BUILD / "raw-decoder"
DEPENDENCIES = BUILD / "raw-decoder-source"
COMPILER = BUILD / "raw-decoder-toolchain"
HELPER = Path(__file__).with_name("photo_raw_decoder.cpp")
UPSTREAM = "09ae0866fbbbec8fe143cee926ebdc6e465da0a9"
UPSTREAM_SHA256 = "9d8895665f962b6facf62976b42c790af1f65d9924c166bf099335ad255c77e3"
VERSION = "0.23.0-Snapshot202611"
EXE = "PhotoRawDecoder.exe"
LICENSES = ("COPYRIGHT", "LICENSE.CDDL", "LICENSE.LGPL")


def build_key():
    return sha256(Path(__file__).read_bytes() + HELPER.read_bytes()).hexdigest()


def decoder_source():
    archive = DEPENDENCIES / f"LibRaw-{UPSTREAM}.zip"
    if not archive.is_file() or sha256(archive.read_bytes()).hexdigest() != UPSTREAM_SHA256:
        address = f"https://codeload.github.com/LibRaw/LibRaw/zip/{UPSTREAM}"
        print("Downloading the pinned LibRaw source...", flush=True)
        with urlopen(address, timeout=60) as response:
            content = response.read()
        if sha256(content).hexdigest() != UPSTREAM_SHA256:
            raise RuntimeError("LibRaw source checksum mismatch")
        archive.write_bytes(content)
    source = DEPENDENCIES / f"LibRaw-{UPSTREAM}"
    if not (source / "Makefile.msvc").is_file():
        with ZipFile(archive) as files:
            files.extractall(DEPENDENCIES)
    return source, archive


def main():
    executable = OUTPUT / EXE
    stamp = OUTPUT / ".build-key"
    key = build_key()
    if executable.is_file() and stamp.is_file() and stamp.read_text(encoding="ascii") == key:
        return

    OUTPUT.mkdir(parents=True, exist_ok=True)
    DEPENDENCIES.mkdir(parents=True, exist_ok=True)
    zig = COMPILER / "ziglang" / "zig.exe"
    if not zig.is_file():
        subprocess.run([sys.executable, "-m", "pip", "install", "--target", str(COMPILER),
                        "ziglang==0.15.2"], check=True)
    source, archive = decoder_source()
    makefile = (source / "Makefile.msvc").read_text(encoding="utf-8")
    sources = sorted(set(re.findall(r"/c (src\\[\w\\]+\.cpp)", makefile)))
    if not any(path.endswith(r"\nikonhe.cpp") for path in sources):
        raise RuntimeError("The pinned LibRaw source is missing the Nikon HE decoder")

    compiler_env = dict(os.environ, ZIG_GLOBAL_CACHE_DIR=str(BUILD / "zig-cache"))
    with TemporaryDirectory(prefix="raw-build-", dir=BUILD) as temporary:
        work = Path(temporary)
        candidate = work / EXE
        response = work / "build.rsp"
        args = ["-target", "x86_64-windows-gnu", "-std=c++17", "-O2", "-municode", "-static",
                "-Wno-macro-redefined", "-D_USE_MATH_DEFINES=", "-DLIBRAW_NODLL",
                "-DLIBRAW_BUILDLIB", "-I", str(source), str(HELPER),
                *(str(source / name) for name in sources), "-lws2_32", "-o", str(candidate)]
        response.write_text(subprocess.list2cmdline(args), encoding="utf-8")
        print("Building the Nikon HE/HE* RAW decoder...", flush=True)
        subprocess.run([str(zig), "c++", f"@{response}"], cwd=ROOT, env=compiler_env, check=True)
        if subprocess.check_output([candidate, "--version"], text=True, timeout=15).strip() != VERSION:
            raise RuntimeError("Unexpected LibRaw decoder version")
        for filename in LICENSES:
            shutil.copyfile(source / filename, OUTPUT / filename)
        shutil.copyfile(archive, OUTPUT / "LibRaw-source.zip")
        os.replace(candidate, executable)
        stamp.write_text(key, encoding="ascii")


if __name__ == "__main__":
    main()
