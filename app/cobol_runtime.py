from __future__ import annotations

import hashlib
import importlib.util
import os
import shutil
import subprocess
import time
from pathlib import Path

from .config import FIXTURE_DIR, GNUCOBOL_WIN, SAMPLE_DIR, settings


class CobolRuntimeError(RuntimeError):
    pass


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class CobolRuntime:
    def __init__(self) -> None:
        self._docker_checked = False
        self._docker_ok = False
        self._docker_detail = "not checked"

    def _native_cobc(self) -> Path | None:
        candidates = [
            GNUCOBOL_WIN / "bin" / "cobc.exe",
            GNUCOBOL_WIN / "bin" / "cobc",
        ]
        for candidate in candidates:
            if candidate.exists():
                return candidate
        found = shutil.which("cobc")
        return Path(found) if found else None

    def _docker(self) -> tuple[bool, str]:
        if self._docker_checked:
            return self._docker_ok, self._docker_detail
        self._docker_checked = True
        if shutil.which("docker") is None:
            self._docker_ok = False
            self._docker_detail = "Docker CLI not installed"
            return self._docker_ok, self._docker_detail
        try:
            check = subprocess.run(
                ["docker", "image", "inspect", settings.cobol_docker_image],
                capture_output=True,
                text=True,
                timeout=8,
            )
        except Exception as exc:  # noqa: BLE001
            self._docker_ok = False
            self._docker_detail = f"Docker unavailable: {exc}"
            return self._docker_ok, self._docker_detail
        if check.returncode == 0:
            self._docker_ok = True
            self._docker_detail = f"image {settings.cobol_docker_image} ready"
        else:
            self._docker_ok = False
            self._docker_detail = (
                f"Docker present but image {settings.cobol_docker_image} is missing. "
                "Run scripts/setup_docker.ps1 (or .sh) before the demo."
            )
        return self._docker_ok, self._docker_detail

    def select(self) -> str:
        requested = settings.cobol_runtime
        docker_ok, _ = self._docker()
        native = self._native_cobc()
        if requested == "docker":
            return "docker" if docker_ok else ("native" if native else "oracle")
        if requested == "native":
            return "native" if native else ("docker" if docker_ok else "oracle")
        if requested == "oracle":
            return "oracle"
        if docker_ok:
            return "docker"
        if native:
            return "native"
        return "oracle"

    def status(self) -> dict:
        docker_ok, docker_detail = self._docker()
        native = self._native_cobc()
        selected = self.select()
        labels = {
            "docker": "GnuCOBOL · Docker",
            "native": "GnuCOBOL 3.2 · native",
            "oracle": "Compatibility oracle · fallback",
        }
        notes = {
            "docker": docker_detail,
            "native": f"Portable compiler at {native}" if native else "cobc not found",
            "oracle": "No GnuCOBOL runtime detected; bundled synthetic sample can still be demonstrated.",
        }
        return {
            "selected": selected,
            "label": labels[selected],
            "detail": notes[selected],
            "requested": settings.cobol_runtime,
            "docker": {"available": docker_ok, "detail": docker_detail},
            "native": {"available": bool(native), "detail": str(native) if native else None},
            "warning": (
                "Docker/GnuCOBOL is not available in this environment. The demo is using a "
                "clearly-labelled compatibility fallback; build the Docker image for the real run."
                if selected == "oracle"
                else None
            ),
        }

    def run(self, source_path: Path, input_path: Path, output_path: Path, workdir: Path) -> dict:
        selected = self.select()
        if output_path.exists():
            output_path.unlink()
        if selected == "docker":
            return self._run_docker(source_path, input_path, output_path, workdir)
        if selected == "native":
            return self._run_native(source_path, input_path, output_path, workdir)
        return self._run_oracle(source_path, input_path, output_path, workdir)

    # -- native GnuCOBOL -------------------------------------------------
    def _native_env(self, cobc: Path) -> dict:
        env = dict(os.environ)
        base = cobc.parent.parent
        env["PATH"] = str(cobc.parent) + os.pathsep + env.get("PATH", "")
        env["COB_CONFIG_DIR"] = str(base / "config")
        env["COB_COPY_DIR"] = str(base / "copy")
        env["COB_CFLAGS"] = f'-I"{base / "include"}"'
        env["COB_LDFLAGS"] = f'-L"{base / "lib"}"'
        env["COB_LIBRARY_PATH"] = str(base / "extras")
        env["COB_TERM"] = "dumb"
        return env

    def _run_native(self, source_path: Path, input_path: Path, output_path: Path, workdir: Path) -> dict:
        cobc = self._native_cobc()
        if not cobc:
            raise CobolRuntimeError("GnuCOBOL compiler not found.")
        env = self._native_env(cobc)
        executable = workdir / ("cobol_program.exe" if os.name == "nt" else "cobol_program")
        started = time.perf_counter()
        compile_result = subprocess.run(
            [str(cobc), "-x", "-free", str(source_path), "-o", str(executable)],
            cwd=str(workdir),
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        if compile_result.returncode != 0 or not executable.exists():
            return {
                "ok": False,
                "runtime": "native",
                "label": "GnuCOBOL 3.2 · native",
                "compile_stdout": compile_result.stdout[-4000:],
                "compile_stderr": compile_result.stderr[-4000:],
                "stdout": "",
                "stderr": "GnuCOBOL compilation failed",
                "duration_ms": round((time.perf_counter() - started) * 1000),
                "output_text": "",
            }
        run_env = dict(env)
        run_env["COBOL_INPUT"] = str(input_path)
        run_env["COBOL_OUTPUT"] = str(output_path)
        run_result = subprocess.run(
            [str(executable)],
            cwd=str(workdir),
            env=run_env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        duration = round((time.perf_counter() - started) * 1000)
        output_text = output_path.read_text(encoding="utf-8", errors="replace") if output_path.exists() else ""
        version = self._cobc_version(cobc, env)
        return {
            "ok": run_result.returncode == 0 and bool(output_text),
            "runtime": "native",
            "label": "GnuCOBOL 3.2 · native",
            "version": version,
            "compile_stdout": compile_result.stdout[-4000:],
            "compile_stderr": compile_result.stderr[-4000:],
            "stdout": run_result.stdout[-4000:],
            "stderr": run_result.stderr[-4000:],
            "duration_ms": duration,
            "output_text": output_text,
        }

    @staticmethod
    def _cobc_version(cobc: Path, env: dict) -> str:
        try:
            result = subprocess.run([str(cobc), "--version"], capture_output=True, text=True, timeout=8, env=env)
            return (result.stdout or result.stderr).splitlines()[0]
        except Exception:
            return "GnuCOBOL"

    # -- Docker GnuCOBOL -------------------------------------------------
    def _run_docker(self, source_path: Path, input_path: Path, output_path: Path, workdir: Path) -> dict:
        docker_ok, detail = self._docker()
        if not docker_ok:
            raise CobolRuntimeError(detail)
        mount = f"{workdir}:{ '/work' }"
        command = [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "-v",
            mount,
            settings.cobol_docker_image,
            "/work/input.cob",
            "/work/input.dat",
            "/work/cobol_output.txt",
        ]
        started = time.perf_counter()
        result = subprocess.run(command, capture_output=True, text=True, timeout=90)
        duration = round((time.perf_counter() - started) * 1000)
        output_text = output_path.read_text(encoding="utf-8", errors="replace") if output_path.exists() else ""
        return {
            "ok": result.returncode == 0 and bool(output_text),
            "runtime": "docker",
            "label": "GnuCOBOL · Docker",
            "version": f"Docker image {settings.cobol_docker_image}",
            "compile_stdout": "",
            "compile_stderr": "",
            "stdout": result.stdout[-4000:],
            "stderr": result.stderr[-4000:],
            "duration_ms": duration,
            "output_text": output_text,
        }

    # -- explicit fallback ----------------------------------------------
    def _run_oracle(self, source_path: Path, input_path: Path, output_path: Path, workdir: Path) -> dict:
        sample_hash = _sha256(SAMPLE_DIR / "interest_tax.cob")
        if _sha256(source_path) != sample_hash:
            raise CobolRuntimeError(
                "No GnuCOBOL runtime is available for a custom module. Install Docker and run "
                "scripts/setup_docker.ps1, or install GnuCOBOL locally."
            )
        spec = importlib.util.spec_from_file_location("cobol_oracle", FIXTURE_DIR / "translation.py")
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        input_text = input_path.read_text(encoding="utf-8")
        outputs = module.process_text(input_text)
        output_path.write_text("\n".join(outputs) + "\n", encoding="utf-8", newline="")
        return {
            "ok": True,
            "runtime": "oracle",
            "label": "Compatibility oracle · fallback",
            "version": "No GnuCOBOL runtime detected",
            "compile_stdout": "",
            "compile_stderr": "",
            "stdout": "oracle fallback",
            "stderr": "",
            "duration_ms": 2,
            "output_text": output_path.read_text(encoding="utf-8"),
            "warning": (
                "Docker/GnuCOBOL was unavailable. This run used the bundled Python compatibility "
                "oracle for the synthetic sample, not the real COBOL binary. Install Docker and "
                "build the image for a genuine execution."
            ),
        }


cobol_runtime = CobolRuntime()
