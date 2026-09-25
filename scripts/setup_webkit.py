#!/usr/bin/env python3
"""
Setup WebKit repository for security research.
Clones WebKit from GitHub with sparse checkout to save space.
"""

import os
import subprocess
import sys
import argparse
from pathlib import Path

WEBKIT_GIT_URL = "https://github.com/WebKit/WebKit.git"
DEFAULT_WEBKIT_DIR = Path.home() / "webkit-src"

# Directories we care about for security research (saves ~90% of clone size)
ESSENTIAL_PATHS = [
    "Source/JavaScriptCore",
    "Source/WebCore",
    "Source/WTF",
    "Source/cmake",
    "Source/ThirdParty",
    "Tools",
    "Makefile",
    "CMakeLists.txt",
]


def run_cmd(cmd, cwd=None, check=True):
    """Run shell command with error handling."""
    print(f"[CMD] {' '.join(cmd)}")
    result = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if check and result.returncode != 0:
        print(f"[ERROR] Command failed: {result.stderr}")
        sys.exit(1)
    return result


def clone_webkit(webkit_dir: Path, full_clone: bool = False):
    """Clone WebKit with optional sparse checkout."""
    if webkit_dir.exists():
        print(f"[INFO] WebKit directory exists: {webkit_dir}")
        print("[INFO] Pulling latest changes...")
        run_cmd(["git", "pull"], cwd=webkit_dir)
        return

    print(f"[INFO] Cloning WebKit to {webkit_dir}")
    webkit_dir.parent.mkdir(parents=True, exist_ok=True)

    if full_clone:
        # Full clone (takes longer, ~5GB)
        run_cmd(["git", "clone", WEBKIT_GIT_URL, str(webkit_dir)])
    else:
        # Sparse checkout for faster clone (~500MB vs 5GB)
        print("[INFO] Using sparse checkout for essential paths only")
        webkit_dir.mkdir(parents=True)

        # Initialize git and setup sparse checkout
        run_cmd(["git", "init"], cwd=webkit_dir)
        run_cmd(["git", "remote", "add", "origin", WEBKIT_GIT_URL], cwd=webkit_dir)
        run_cmd(["git", "config", "core.sparseCheckout", "true"], cwd=webkit_dir)

        # Write sparse checkout patterns
        sparse_checkout_file = webkit_dir / ".git" / "info" / "sparse-checkout"
        sparse_checkout_file.parent.mkdir(parents=True, exist_ok=True)
        sparse_checkout_file.write_text("\n".join(ESSENTIAL_PATHS))

        # Fetch and checkout
        print("[INFO] Fetching (this may take a few minutes)...")
        run_cmd(["git", "pull", "origin", "main"], cwd=webkit_dir, check=False)
        # Try master if main fails (older repos)
        if not (webkit_dir / "Source" / "JavaScriptCore").exists():
            run_cmd(["git", "pull", "origin", "master"], cwd=webkit_dir)

    print(f"[SUCCESS] WebKit cloned to {webkit_dir}")


def check_deps():
    """Check for required dependencies."""
    deps = {
        "git": "git --version",
        "cmake": "cmake --version",
        "python3": "python3 --version",
        "clang": "clang --version",
    }

    missing = []
    for name, cmd in deps.items():
        result = subprocess.run(cmd.split(), capture_output=True)
        if result.returncode != 0:
            missing.append(name)
        else:
            version = result.stdout.decode().split('\n')[0]
            print(f"[OK] {name}: {version}")

    if missing:
        print(f"\n[WARNING] Missing dependencies: {', '.join(missing)}")
        print("[INFO] Install on macOS: xcode-select --install")
        print("[INFO] Install on Linux: sudo apt install git cmake python3 clang lld")
        return False
    return True


def main():
    parser = argparse.ArgumentParser(description="Setup WebKit for security research")
    parser.add_argument("--dir", type=Path, default=DEFAULT_WEBKIT_DIR,
                        help="Directory to clone WebKit (default: ~/webkit-src)")
    parser.add_argument("--full", action="store_true",
                        help="Full clone instead of sparse checkout")
    args = parser.parse_args()

    print("=" * 60)
    print("WebKit Security Research Setup")
    print("=" * 60)

    check_deps()
    clone_webkit(args.dir, args.full)

    print("\n" + "=" * 60)
    print("Setup complete!")
    print("=" * 60)
    print(f"WebKit source: {args.dir}")
    print(f"\nNext steps:")
    print(f"  1. Run: ./scripts/build_jsc_asan.sh {args.dir}")
    print(f"  2. Or manually: cd {args.dir}/Tools/Scripts && ./build-jsc --debug --asan")


if __name__ == "__main__":
    main()
