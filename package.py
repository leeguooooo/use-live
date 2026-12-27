"""Build a single Python executable from a fixed source allowlist. No bundled device data."""

from pathlib import Path
import hashlib
import zipfile
import tarfile
import gzip
import subprocess


def main():
    base = Path(__file__).resolve().parent
    out = base / "dist"
    out.mkdir(exist_ok=True)
    binary = out / "use-live"
    with binary.open("wb") as f:
        f.write(b"#!/usr/bin/env python3\n")
        with zipfile.ZipFile(f, "w") as z:
            z.writestr(
                zipfile.ZipInfo("__main__.py"),
                "import use_live\nraise SystemExit(use_live.main())\n",
            )
            for name in (
                "use_live.py",
                "family.py",
                "mcp_live.py",
                "mcp_jobs.py",
                "job_events.py",
                "live_stream.py",
                "live_wake.py",
                "live_page.py",
                "live_screen.py",
                "live_hub.py",
                "model_link.py",
                "wifi_guard.py",
                "wifi_apps.py",
                "wifi_settings.py",
                "legacy_settings.py",
            ):
                content = (base / name).read_bytes()
                compile(content, name, "exec")
                z.writestr(zipfile.ZipInfo(name), content)
    binary.chmod(0o755)
    subprocess.run([str(binary), "--version"], check=True, cwd=out)
    digest = hashlib.sha256(binary.read_bytes()).hexdigest()
    (out / "use-live.sha256").write_text(f"{digest}  use-live\n")
    archive = out / "use-live-posix.tar.gz"
    with (
        archive.open("wb") as raw,
        gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=0) as gz,
        tarfile.open(fileobj=gz, mode="w") as tar,
    ):
        for file in [
            binary,
            out / "use-live.sha256",
            base / "INSTALL.md",
            base / "FAMILY.md",
            base / "apple_stream.swift",
            base / "voice_source.py",
            base / "install.sh",
            base / "README.md",
            base / "example-status.json",
            base / "example-mcp.json",
            base / "example-stream.json",
            base / "example-policy.json",
            base / "example-wifi-apps.json",
            base / "skills/use-live-family/SKILL.md",
            base / ".mcp.json",
            base / ".codex-plugin/plugin.json",
            base / ".codex-plugin/mcp.json",
            base / ".claude-plugin/plugin.json",
            base / "macos/FamilyPanel.swift",
            base / "macos/build-panel.sh",
        ]:
            meta = tarfile.TarInfo(
                "use-live/"
                + (
                    file.name
                    if file.parent == out
                    else file.relative_to(base).as_posix()
                )
            )
            meta.mode = (
                0o755
                if file.name in ("use-live", "install.sh", "build-panel.sh")
                else 0o644
            )
            meta.size = file.stat().st_size
            with file.open("rb") as stream:
                tar.addfile(meta, stream)
    sha = hashlib.sha256(archive.read_bytes()).hexdigest()
    (out / (archive.name + ".sha256")).write_text(f"{sha}  {archive.name}\n")
    print(digest, sha)


if __name__ == "__main__":
    main()
