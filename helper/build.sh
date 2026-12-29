#!/bin/bash
# Cross-compile an iPad helper (pointer or probe) for arm64 iOS 12.
# Works on Linux, WSL2, or macOS. Override BUILD_ROOT, TOOLCHAIN_BIN, or IOS_SDK if stored elsewhere.
set -e
TARGET_NAME="${1:-pointer}"
cd "$(dirname "$0")/$TARGET_NAME"

BUILD_ROOT="${BUILD_ROOT:-${THEOS:-$([ -d "$HOME/theos" ] && echo "$HOME/theos" || echo "$HOME/ipad-build")}}"
if [ "$(uname -s)" = "Darwin" ] && [ -z "$TOOLCHAIN_BIN" ] && command -v xcrun >/dev/null 2>&1; then
    CLANG="${CLANG:-$(xcrun --sdk iphoneos --find clang)}"
    IOS_SDK="${IOS_SDK:-$(xcrun --sdk iphoneos --show-sdk-path)}"
    LDID="${LDID:-$(command -v ldid)}"
else
    ulimit -v 3000000 2>/dev/null || true
    TOOLCHAIN_BIN="${TOOLCHAIN_BIN:-$BUILD_ROOT/toolchain/linux/iphone/bin}"
    if [ -z "$IOS_SDK" ]; then
        if [ -d "$BUILD_ROOT/sdks/iPhoneOS12.4.sdk" ]; then IOS_SDK="$BUILD_ROOT/sdks/iPhoneOS12.4.sdk"
        else IOS_SDK="$BUILD_ROOT/sdk/iPhoneOS12.4.sdk"; fi
    fi
    CLANG="$TOOLCHAIN_BIN/clang"
    LDID="$TOOLCHAIN_BIN/ldid"
    export PATH="$TOOLCHAIN_BIN:$PATH"
fi

nice "$CLANG" -target arm64-apple-ios12.0 -isysroot "$IOS_SDK" -O2 -Wall -Wno-multichar \
  -Wno-deprecated-declarations -framework Foundation -framework QuartzCore -framework CoreGraphics \
  -framework CoreMedia -framework CoreVideo -framework VideoToolbox -framework IOSurface \
  -o "$TARGET_NAME" "$TARGET_NAME.m"
"$LDID" -Sentitlements.plist "$TARGET_NAME"
if command -v sha256sum >/dev/null 2>&1; then sha256sum "$TARGET_NAME"; else shasum -a 256 "$TARGET_NAME"; fi
