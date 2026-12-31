"""Compiler launcher for ROCm 5.7 / gfx803 compatibility builds.

ROCm 5.7's Windows HIP runtime crashes (0xC0000005 in amdhip64.dll) when a kernel's
user argument block occupies an odd number of 8-byte slots: the hidden arguments
then start at 8 mod 16.  Padding the user argument area to 16 bytes fixes the
runtime.  This launcher intercepts HIP `.cu` compiles (clang++ -x hip) and:

1. compiles the device code to AMDGPU assembly (`--cuda-device-only -S`),
2. shifts hidden-arg offsets / s_load offsets by 8 for affected kernels,
3. reassembles and links the device code object, bundles it,
4. compiles the host side with the patched device bundle embedded.

Everything else (normal C/C++ compiles, compiler probes) is passed straight
through to the real compiler.  Standalone: no package imports required because
the panel copies this script into its cache directory and calls it via a .cmd
launcher.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

_OFFSET_RE = re.compile(r"^(\s*)- \.offset:\s+(\d+)")
_KIND_RE = re.compile(r"^\s+\.value_kind:\s+(\S+)")
_NAME_RE = re.compile(r"^\s+\.name:\s+(\S+)")
_SIZE_RE = re.compile(r"^(\s+\.kernarg_segment_size:\s+)(\d+)")
_LABEL_RE = re.compile(r"^([A-Za-z_][\w.$]*):")
_LOAD_RE = re.compile(
    r"^(\s*)(s_load_dword(?:x(?:2|4|8|16))?)(\s+)(s(?:\[\d+:\d+\]|\d+))(\s*,\s*s\[4:5\],\s*0x)([0-9a-fA-F]+)"
)
# LLVM materializes a pointer to the hidden-argument area when a kernel reads
# grid dimensions or workgroup sizes through a base pointer:
#   s_add_u32 s2, s4, 0x98     ; s2:s3 = kernarg + hidden_base
# That immediate must move along with the hidden arg offsets.
_ADDR_RE = re.compile(
    r"^(\s*)(s_add_(?:u32|i32))(\s+)(s(?:\[\d+:\d+\]|\d+))(\s*,\s*s4,\s*)(0x[0-9a-fA-F]+|\d+)"
)
_LOAD_WIDTH = {
    "s_load_dword": 4,
    "s_load_dwordx2": 8,
    "s_load_dwordx4": 16,
    "s_load_dwordx8": 32,
    "s_load_dwordx16": 64,
}


def patch_asm_text(text: str) -> tuple[str, int]:
    """Pad hidden-arg offsets for kernels whose user args end at 8 mod 16."""
    lines = text.splitlines(keepends=True)
    meta_start = meta_end = None
    for i, line in enumerate(lines):
        if line.strip() == ".amdgpu_metadata":
            meta_start = i
        if ".end_amdgpu_metadata" in line:
            meta_end = i
            break
    if meta_start is None or meta_end is None:
        return text, 0

    starts = [i for i in range(meta_start, meta_end) if re.match(r"^\s*- \.args:", lines[i])]
    starts.append(meta_end)
    info: dict[str, tuple[int, int, int]] = {}
    patched = 0
    for bi in range(len(starts) - 1):
        start, end = starts[bi], starts[bi + 1]
        args: list[dict] = []
        cur = None
        for idx in range(start, end):
            line = lines[idx]
            m = _OFFSET_RE.match(line)
            if m:
                cur = {"line": idx, "offset": int(m.group(2)), "kind": ""}
                args.append(cur)
                continue
            if cur is not None:
                mk = _KIND_RE.match(line)
                if mk:
                    cur["kind"] = mk.group(1)
                    cur = None
        name = ""
        old_size = None
        size_idx = None
        for idx in range(start, end):
            line = lines[idx]
            m = _NAME_RE.match(line)
            if m:
                name = m.group(1)
            m = _SIZE_RE.match(line)
            if m:
                old_size = int(m.group(2))
                size_idx = idx
        hidden = [a for a in args if a["kind"].startswith("hidden_")]
        if not name or old_size is None or not hidden:
            continue
        user_size = min(a["offset"] for a in hidden)
        pad = 8 if user_size % 16 == 8 else 0
        if not pad:
            continue
        patched += 1
        for a in args:
            if a["kind"].startswith("hidden_"):
                lines[a["line"]] = re.sub(
                    r"(\.offset:\s+)(\d+)",
                    lambda m, pad=pad: m.group(1) + str(int(m.group(2)) + pad),
                    lines[a["line"]],
                )
        lines[size_idx] = re.sub(
            r"(\.kernarg_segment_size:\s+)(\d+)",
            lambda m, pad=pad: m.group(1) + str(int(m.group(2)) + pad),
            lines[size_idx],
        )
        info[name] = (user_size, old_size, pad)

    out: list[str] = []
    cur_label = None
    directive_kernel = None
    for line in lines:
        ml = _LABEL_RE.match(line)
        if ml:
            cur_label = ml.group(1)
        if re.match(r"^\s*\.amdhsa_kernel\s+", line):
            directive_kernel = line.split()[-1]
        elif ".end_amdhsa_kernel" in line:
            directive_kernel = None
        if directive_kernel in info:
            _, _, pad = info[directive_kernel]
            m2 = re.match(r"^(\s*\.amdhsa_kernarg_size\s+)(\d+)", line)
            if m2:
                line = m2.group(1) + str(int(m2.group(2)) + pad) + line[m2.end() :]
        if cur_label in info:
            user_size, old_size, pad = info[cur_label]
            ma = _ADDR_RE.match(line)
            if ma:
                indent, mnem, sep, dest, off_sep, raw_val = ma.groups()
                val = int(raw_val, 0)
                if user_size <= val <= old_size:
                    new_val = f"0x{val + pad:x}" if raw_val.lower().startswith("0x") else str(val + pad)
                    line = line[: ma.start(6)] + new_val + line[ma.end(6) :]
            m3 = _LOAD_RE.match(line)
            if m3:
                indent, mnem, sep, dest, off_sep, hex_val = m3.groups()
                val = int(hex_val, 16)
                width = _LOAD_WIDTH.get(mnem, 4)
                if val >= user_size and val < old_size:
                    new_val = format(val + pad, "x")
                    line = line[: m3.start(6)] + new_val + line[m3.end(6) :]
                elif val < user_size and val + width > user_size:
                    # A wide load straddles the user/hidden boundary: the user part
                    # stays at its offset while the hidden part moved by +pad.  Split
                    # it into one s_load_dword per 32-bit word (the SGPR mapping and
                    # ordering stay identical).
                    nm = re.match(r"s(?:\[(\d+):\d+\]|(\d+))$", dest)
                    if not nm:
                        raise RuntimeError(f"{cur_label}: cannot parse load destination {dest!r}")
                    start_reg = int(nm.group(1) or nm.group(2))
                    ending = line[m3.end() :]
                    chunks = []
                    for k in range(width // 4):
                        part_off = val + 4 * k
                        if part_off >= user_size:
                            part_off += pad
                        chunks.append(
                            f"{indent}s_load_dword s{start_reg + k}, s[4:5], 0x{part_off:x}{ending}"
                        )
                    line = "".join(chunks)
        out.append(line)
    return "".join(out), patched


class HipLegacyError(RuntimeError):
    """Compiler launcher failure that already carries source/step/arch context."""


class ResponseFileError(ValueError):
    """An ``@response`` file referenced by the compiler command could not be read."""


DEFAULT_TIMEOUT = 600.0
_TIMEOUT_ENV = "LP_HIP_LEGACY_TIMEOUT"
_LOG_ENV = "LP_HIP_LEGACY_LOG"


def _timeout_seconds() -> float:
    raw = os.environ.get(_TIMEOUT_ENV, "").strip()
    if raw:
        try:
            value = float(raw)
        except ValueError:
            value = 0.0
        if value > 0:
            return value
    return DEFAULT_TIMEOUT


def _log_enabled() -> bool:
    return os.environ.get(_LOG_ENV, "").strip().lower() in ("1", "true", "yes", "on")


def _context(source: str, step: str, arch: str) -> str:
    return f"source={source or '?'} step={step} arch={arch or '?'}"


def _find_source(args: list[str]) -> str:
    for arg in reversed(args):
        if not arg.startswith("-") and arg.lower().endswith((".cu", ".hip")):
            return arg
    return ""


def _value_after(args: list[str], flag: str) -> str:
    for i, arg in enumerate(args):
        if arg == flag and i + 1 < len(args):
            return args[i + 1]
    return ""


def _offload_arch(args: list[str]) -> str:
    """Return the first ``--offload-arch`` value in ``--offload-arch=X`` or separated form."""
    for i, arg in enumerate(args):
        if arg.startswith("--offload-arch="):
            return arg.split("=", 1)[1].split(",")[0].strip()
        if arg == "--offload-arch" and i + 1 < len(args):
            return args[i + 1].split(",")[0].strip()
    return ""


def _split_response_file(text: str) -> list[str]:
    """Split a clang response file with simple shell-like single/double quote handling."""
    tokens: list[str] = []
    current: list[str] = []
    quote = ""
    started = False
    i = 0
    length = len(text)
    while i < length:
        ch = text[i]
        if quote:
            if ch == quote:
                quote = ""
            elif ch == "\\" and quote == '"' and i + 1 < length and text[i + 1] == '"':
                current.append('"')
                i += 1
            else:
                current.append(ch)
        elif ch in ('"', "'"):
            quote = ch
            started = True
        elif ch.isspace():
            if started:
                tokens.append("".join(current))
                current = []
                started = False
        else:
            current.append(ch)
            started = True
        i += 1
    if started:
        tokens.append("".join(current))
    return tokens


def _read_response_file(path_text: str) -> str:
    path = Path(path_text)
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ResponseFileError(f"cannot read response file {path_text!r}: {exc}") from exc
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("utf-8", errors="replace")


def expand_response_files(args: list[str], _depth: int = 0) -> list[str]:
    """Expand ``@file`` arguments recursively (simple shell-like quoting)."""
    if _depth > 8:
        raise ResponseFileError("response file nesting is too deep")
    expanded: list[str] = []
    for arg in args:
        if arg.startswith("@") and len(arg) > 1:
            text = _read_response_file(arg[1:])
            expanded.extend(expand_response_files(_split_response_file(text), _depth + 1))
        else:
            expanded.append(arg)
    return expanded


def _run(cmd: list[str], label: str, *, source: str = "", arch: str = "") -> subprocess.CompletedProcess:
    timeout = _timeout_seconds()
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise HipLegacyError(
            f"{label} timed out after {timeout:g}s ({_context(source, label, arch)})"
        ) from exc
    except OSError as exc:
        raise HipLegacyError(
            f"{label} could not start {cmd[0]!r}: {exc} ({_context(source, label, arch)})"
        ) from exc
    if proc.returncode != 0:
        sys.stderr.write(
            f"[hip-legacy] {label} failed (exit {proc.returncode}; {_context(source, label, arch)})\n"
        )
        if proc.stdout:
            sys.stderr.write(proc.stdout[-4000:] + "\n")
        if proc.stderr:
            sys.stderr.write(proc.stderr[-4000:] + "\n")
    return proc


def _passthrough(
    compiler: str,
    args: list[str],
    *,
    source: str = "",
    arch: str = "",
    step: str = "passthrough",
) -> int:
    timeout = _timeout_seconds()
    try:
        return subprocess.call([compiler, *args], timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise HipLegacyError(f"{step} timed out after {timeout:g}s ({_context(source, step, arch)})") from exc
    except OSError as exc:
        raise HipLegacyError(
            f"{step} could not start compiler {compiler!r}: {exc} ({_context(source, step, arch)})"
        ) from exc


def _strip_compile_args(args: list[str], source: str) -> tuple[list[str], list[str], list[str]]:
    """Return (base_args, dep_args, output) with -x/-o/-c/dep/source/arch removed."""
    base: list[str] = []
    dep: list[str] = []
    output = ""
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "-x" and i + 1 < len(args):
            i += 2
            continue
        if arg in ("-c", source):
            i += 1
            continue
        if arg == "-o" and i + 1 < len(args):
            output = args[i + 1]
            i += 2
            continue
        if arg in ("-MD", "-MMD"):
            dep.append(arg)
            i += 1
            continue
        if arg in ("-MT", "-MQ", "-MF") and i + 1 < len(args):
            dep += [arg, args[i + 1]]
            i += 2
            continue
        if arg == "--offload-arch":
            i += 2 if i + 1 < len(args) else 1
            continue
        if arg.startswith("--offload-arch="):
            i += 1
            continue
        base.append(arg)
        i += 1
    return base, dep, output


def compile_hip(compiler: str, args: list[str], source: str) -> int:
    arch = _offload_arch(args) or "gfx803"
    base, dep, output = _strip_compile_args(args, source)
    if not output:
        return _passthrough(compiler, args, source=source, arch=arch, step="compile")

    bin_dir = Path(compiler).resolve().parent
    clang = str(bin_dir / ("clang.exe" if os.name == "nt" else "clang"))
    lld = str(bin_dir / ("ld.lld.exe" if os.name == "nt" else "ld.lld"))
    bundler = str(bin_dir / ("clang-offload-bundler.exe" if os.name == "nt" else "clang-offload-bundler"))
    if not Path(clang).is_file():
        clang = compiler

    tmp = Path(tempfile.mkdtemp(prefix="lp-hip-"))
    try:
        raw_s = tmp / "dev.s"
        patched_s = tmp / "dev_patched.s"
        dev_o = tmp / "dev.o"
        dev_out = tmp / "dev.out"
        hipfb = tmp / "dev.hipfb"

        proc = _run(
            [
                compiler,
                *base,
                "-x",
                "hip",
                f"--offload-arch={arch}",
                "--cuda-device-only",
                "-S",
                source,
                "-o",
                str(raw_s),
            ],
            "device assembly",
            source=source,
            arch=arch,
        )
        if proc.returncode != 0:
            return proc.returncode
        try:
            text, patched = patch_asm_text(raw_s.read_text(encoding="utf-8", errors="ignore"))
        except Exception as exc:  # noqa: BLE001 - preserve context for the build log
            raise HipLegacyError(f"patch failed: {exc} ({_context(source, 'patch', arch)})") from exc
        if not patched:
            # Nothing to patch: let clang do its normal combined compile so the
            # object layout matches a stock build byte-for-byte.
            if _log_enabled():
                sys.stderr.write(f"[hip-legacy] no kernels patched ({_context(source, 'patch', arch)})\n")
            return _passthrough(compiler, args, source=source, arch=arch, step="passthrough")
        if _log_enabled():
            sys.stderr.write(
                f"[hip-legacy] patched {patched} kernel(s) ({_context(source, 'patch', arch)})\n"
            )
        patched_s.write_text(text, encoding="utf-8")

        proc = _run(
            [
                clang,
                "-x",
                "assembler",
                "-target",
                "amdgcn-amd-amdhsa",
                f"-mcpu={arch}",
                "-c",
                str(patched_s),
                "-o",
                str(dev_o),
            ],
            "assemble",
            source=source,
            arch=arch,
        )
        if proc.returncode != 0:
            return proc.returncode
        proc = _run(
            [
                lld,
                "-flavor",
                "gnu",
                "-m",
                "elf64_amdgpu",
                "--no-undefined",
                "-shared",
                "-plugin-opt=-amdgpu-internalize-symbols",
                f"-plugin-opt=mcpu={arch}",
                "-plugin-opt=O2",
                "--lto-CGO2",
                "-o",
                str(dev_out),
                str(dev_o),
            ],
            "device link",
            source=source,
            arch=arch,
        )
        if proc.returncode != 0:
            return proc.returncode
        # The host triple and `-input=nul` below were validated with ROCm 5.7 on
        # Windows (the original gfx803 target).  TODO(P0-1): derive the host triple and
        # null input path per platform only after validating clang-offload-bundler on
        # Linux/macOS; do not blindly change the known-good Windows invocation here.
        proc = _run(
            [
                bundler,
                "-type=o",
                "-bundle-align=4096",
                f"-targets=host-x86_64-unknown-linux,hipv4-amdgcn-amd-amdhsa--{arch}",
                "-input=nul",
                f"-input={dev_out}",
                f"-output={hipfb}",
            ],
            "bundle",
            source=source,
            arch=arch,
        )
        if proc.returncode != 0:
            return proc.returncode

        host_args = [
            *base,
            *dep,
            "-x",
            "hip",
            f"--offload-arch={arch}",
            "--cuda-host-only",
            "-Xclang",
            "-fcuda-include-gpubinary",
            "-Xclang",
            str(hipfb),
            "-c",
            source,
            "-o",
            output,
        ]
        proc = _run([compiler, *host_args], "host compile", source=source, arch=arch)
        return proc.returncode
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        sys.stderr.write("usage: hip_legacy_compile.py <compiler> <args...>\n")
        return 2
    compiler = argv[1]
    source = ""
    arch = ""
    step = "launcher"
    try:
        step = "response file"
        args = expand_response_files(argv[2:])
        arch = _offload_arch(args)
        source = _find_source(args)
        if not arch:
            step = "passthrough"
            return _passthrough(compiler, args, source=source, arch=arch, step=step)
        if not source or "-c" not in args:
            step = "passthrough"
            return _passthrough(compiler, args, source=source, arch=arch, step=step)
        step = "compile"
        return compile_hip(compiler, args, source)
    except Exception as exc:  # noqa: BLE001 - surface any failure to the build log
        message = str(exc)
        if not isinstance(exc, HipLegacyError):
            message = f"{message} ({_context(source, step, arch)})"
        sys.stderr.write(f"[hip-legacy] failed: {message}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
