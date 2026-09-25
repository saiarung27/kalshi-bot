#!/bin/bash
#
# Build ASAN-enabled JavaScriptCore (jsc) for fuzzing and crash detection.
# This produces a debug build with AddressSanitizer to catch memory safety bugs.
#

set -euo pipefail

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

# Configuration
WEBKIT_DIR="${1:-$HOME/webkit-src}"
BUILD_TYPE="Debug"
BUILD_DIR="$WEBKIT_DIR/WebKitBuild/${BUILD_TYPE}"
JOBS=$(sysctl -n hw.ncpu 2>/dev/null || nproc 2>/dev/null || echo 4)

echo -e "${GREEN}========================================${NC}"
echo -e "${GREEN}Building ASAN-enabled JavaScriptCore${NC}"
echo -e "${GREEN}========================================${NC}"
echo "WebKit source: $WEBKIT_DIR"
echo "Build jobs: $JOBS"
echo ""

# Verify WebKit source exists
if [[ ! -d "$WEBKIT_DIR/Source/JavaScriptCore" ]]; then
    echo -e "${RED}ERROR: WebKit source not found at $WEBKIT_DIR${NC}"
    echo "Run: python3 scripts/setup_webkit.py"
    exit 1
fi

# Check for required tools
check_deps() {
    local missing=()

    for cmd in cmake clang python3; do
        if ! command -v "$cmd" &> /dev/null; then
            missing+=("$cmd")
        fi
    done

    if [[ ${#missing[@]} -gt 0 ]]; then
        echo -e "${RED}ERROR: Missing dependencies: ${missing[*]}${NC}"
        echo "Install on macOS: xcode-select --install"
        echo "Install on Linux: sudo apt install cmake clang python3"
        exit 1
    fi

    echo -e "${GREEN}[OK] All build dependencies found${NC}"
}

# Detect platform and set flags
detect_platform() {
    local cmake_flags=""

    if [[ "$OSTYPE" == "darwin"* ]]; then
        echo -e "${YELLOW}[INFO] macOS detected${NC}"
        cmake_flags="-DCMAKE_C_COMPILER=clang -DCMAKE_CXX_COMPILER=clang++"

        # Check for Xcode
        if ! xcode-select -p &> /dev/null; then
            echo -e "${RED}ERROR: Xcode not installed${NC}"
            echo "Run: xcode-select --install"
            exit 1
        fi
    else
        echo -e "${YELLOW}[INFO] Linux detected${NC}"
        cmake_flags="-DCMAKE_C_COMPILER=clang -DCMAKE_CXX_COMPILER=clang++ -DUSE_SYSTEM_MALLOC=ON"
    fi

    echo "$cmake_flags"
}

# Main build function
build_jsc() {
    local platform_flags
    platform_flags=$(detect_platform)

    echo ""
    echo -e "${YELLOW}[BUILD] Configuring with ASAN...${NC}"

    mkdir -p "$BUILD_DIR"
    cd "$WEBKIT_DIR"

    # CMake configuration for ASAN debug build
    cmake -S "$WEBKIT_DIR" -B "$BUILD_DIR" \
        -DCMAKE_BUILD_TYPE=Debug \
        -DPORT=Mac \
        -DENABLE_JIT=ON \
        -DENABLE_WEBASSEMBLY=ON \
        -DCMAKE_C_FLAGS="-fsanitize=address -fno-omit-frame-pointer -g" \
        -DCMAKE_CXX_FLAGS="-fsanitize=address -fno-omit-frame-pointer -g" \
        -DCMAKE_EXE_LINKER_FLAGS="-fsanitize=address" \
        -DCMAKE_SHARED_LINKER_FLAGS="-fsanitize=address" \
        $platform_flags \
        -GNinja 2>/dev/null || \
    cmake -S "$WEBKIT_DIR" -B "$BUILD_DIR" \
        -DCMAKE_BUILD_TYPE=Debug \
        -DPORT=Mac \
        -DENABLE_JIT=ON \
        -DCMAKE_C_FLAGS="-fsanitize=address -fno-omit-frame-pointer -g" \
        -DCMAKE_CXX_FLAGS="-fsanitize=address -fno-omit-frame-pointer -g" \
        $platform_flags

    echo ""
    echo -e "${YELLOW}[BUILD] Compiling JavaScriptCore (this takes 30-60 minutes)...${NC}"

    # Build only jsc target to save time
    if command -v ninja &> /dev/null; then
        ninja -C "$BUILD_DIR" jsc -j"$JOBS"
    else
        cmake --build "$BUILD_DIR" --target jsc --parallel "$JOBS"
    fi

    echo ""
    echo -e "${GREEN}[SUCCESS] Build complete!${NC}"
}

# Verify the binary
verify_binary() {
    local jsc_path="$BUILD_DIR/bin/jsc"

    if [[ ! -f "$jsc_path" ]]; then
        # Try alternative paths
        jsc_path=$(find "$BUILD_DIR" -name "jsc" -type f 2>/dev/null | head -1)
    fi

    if [[ -z "$jsc_path" ]] || [[ ! -f "$jsc_path" ]]; then
        echo -e "${RED}ERROR: jsc binary not found in $BUILD_DIR${NC}"
        exit 1
    fi

    echo -e "${GREEN}[OK] jsc binary: $jsc_path${NC}"

    # Check for ASAN
    if otool -L "$jsc_path" 2>/dev/null | grep -q libasan; then
        echo -e "${GREEN}[OK] Binary linked with ASAN${NC}"
    elif nm "$jsc_path" 2>/dev/null | grep -q __asan; then
        echo -e "${GREEN}[OK] Binary contains ASAN symbols${NC}"
    else
        echo -e "${YELLOW}[WARNING] ASAN may not be properly linked (this is sometimes OK on macOS)${NC}"
    fi

    # Quick smoke test
    echo ""
    echo -e "${YELLOW}[TEST] Running smoke test...${NC}"
    if echo 'print("ASAN build OK");' | "$jsc_path" -; then
        echo -e "${GREEN}[OK] jsc runs successfully${NC}"
    else
        echo -e "${RED}[WARNING] jsc smoke test failed${NC}"
    fi

    # Save path for other tools
    echo "$jsc_path" > "$WEBKIT_DIR/.jsc_path"
    echo "$BUILD_DIR" > "$WEBKIT_DIR/.build_dir"
}

# Print final instructions
print_summary() {
    local jsc_path
    jsc_path=$(cat "$WEBKIT_DIR/.jsc_path" 2>/dev/null || echo "$BUILD_DIR/bin/jsc")

    echo ""
    echo -e "${GREEN}========================================${NC}"
    echo -e "${GREEN}Build Summary${NC}"
    echo -e "${GREEN}========================================${NC}"
    echo "WebKit source:  $WEBKIT_DIR"
    echo "Build directory: $BUILD_DIR"
    echo "jsc binary:     $jsc_path"
    echo ""
    echo "Quick test:"
    echo "  echo 'print(1+1);' | $jsc_path -"
    echo ""
    echo "Next steps:"
    echo "  1. Set JSC_PATH env var: export JSC_PATH=$jsc_path"
    echo "  2. Run fuzzing harness: python3 harness/run_js_case.py <test.js>"
    echo "  3. Check .env file and set your LLM API keys for analysis phase"
}

# Main
check_deps
build_jsc
verify_binary
print_summary
