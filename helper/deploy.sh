#!/bin/bash
# Build and install an iPad helper onto a jailbroken iOS 12 device over SSH.
#
# Usage:
#   IPAD_HOST=root@192.168.1.50 IPAD_KEY=~/.ssh/ipad_ed25519 bash helper/deploy.sh [pointer|probe]
#
# Optional remote Linux build host (when running from Windows Git Bash without WSL):
#   BUILD_HOST=user@linux-box BUILD_KEY=~/.ssh/id_ed25519 IPAD_HOST=root@192.168.1.50 bash helper/deploy.sh pointer
set -e
cd "$(dirname "$0")"

NAME="${1:-pointer}"
IPAD_HOST="${IPAD_HOST:?Set IPAD_HOST (for example: IPAD_HOST=root@192.168.1.50)}"
IPAD_KEY="${IPAD_KEY:-$HOME/.ssh/ipad_ed25519}"
SSH_BIN="${SSH_BIN:-ssh}"
SCP_BIN="${SCP_BIN:-scp}"

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

if [ -n "$BUILD_HOST" ]; then
    BSSH=(ssh -o BatchMode=yes)
    BSCP=(scp -q)
    if [ -n "$BUILD_KEY" ]; then
        BSSH+=(-i "$BUILD_KEY")
        BSCP+=(-i "$BUILD_KEY")
    fi
    "${BSSH[@]}" "$BUILD_HOST" 'mkdir -p ~/ipad-build/helper'
    "${BSCP[@]}" -r build.sh "$NAME" "$BUILD_HOST:ipad-build/helper/"
    "${BSSH[@]}" "$BUILD_HOST" "bash ~/ipad-build/helper/build.sh $NAME"
    "${BSCP[@]}" "$BUILD_HOST:ipad-build/helper/$NAME/$NAME" "$TMP_DIR/$NAME"
else
    bash ./build.sh "$NAME"
    cp "$NAME/$NAME" "$TMP_DIR/$NAME"
fi

LOCAL_BIN="$TMP_DIR/$NAME"
if command -v cygpath >/dev/null 2>&1 && [[ "$SCP_BIN" == *System32* ]]; then
    LOCAL_BIN="$(cygpath -w "$LOCAL_BIN")"
fi

"$SSH_BIN" -i "$IPAD_KEY" -o BatchMode=yes "$IPAD_HOST" 'mkdir -p /var/root/ipad-remote'
"$SCP_BIN" -q -i "$IPAD_KEY" -o BatchMode=yes "$LOCAL_BIN" "$IPAD_HOST:/var/root/ipad-remote/$NAME.new"
"$SSH_BIN" -i "$IPAD_KEY" -o BatchMode=yes "$IPAD_HOST" "cd /var/root/ipad-remote && chmod 755 $NAME.new && mv $NAME.new $NAME"
echo "Installed /var/root/ipad-remote/$NAME on $IPAD_HOST"
