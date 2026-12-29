#!/bin/sh
# Installs the artemis command for your user. No sudo; everything goes into ~/.local.
#
#   curl -fsSL https://raw.githubusercontent.com/alimohammed1624/artemis/main/install.sh | sh
#
# From a pipe it downloads Artemis into ~/.local/lib/artemis. In a checkout,
# ./install.sh links that checkout. Run it again to update.
# --uninstall removes the command. Machines stay in all cases.
set -eu

repository=https://github.com/alimohammed1624/artemis
address=https://raw.githubusercontent.com/alimohammed1624/artemis/main/install.sh

fail() {
    echo "install.sh: $1" >&2
    exit 1
}

# Ours is a link to a file named "artemis" that is beside lib/artemis/cli.py, or
# one whose checkout was moved or deleted.
ours() {
    [ -L "$link" ] || return 1
    target=$(readlink "$link")
    [ "$target" = "$source" ] && return 0
    [ "${target##*/}" = artemis ] || return 1
    [ ! -e "$link" ] || [ -f "${target%/*}/lib/artemis/cli.py" ]
}

# Puts a fresh copy into $program. The old one stays until the new one is complete.
download() {
    if [ -e "$program" ] && [ ! -f "$program/$marker" ]; then
        fail "$program exists and is not from this installer, so it was left alone."
    fi
    for tool in tar gzip; do
        command -v "$tool" >/dev/null 2>&1 || fail "Install $tool first; it unpacks the download."
    done
    archive=${ARTEMIS_ARCHIVE:-$repository/archive/${ARTEMIS_REF:-main}.tar.gz}
    mkdir -p "$(dirname "$program")"
    work=$(mktemp -d "$program.XXXXXX")
    trap 'rm -rf "$work"' EXIT
    trap 'exit 1' HUP INT TERM
    echo "Downloading $archive"
    if command -v curl >/dev/null 2>&1; then
        curl -fsSL --retry 3 -o "$work/archive" "$archive" || fail "The download failed."
    elif command -v wget >/dev/null 2>&1; then
        wget -qO "$work/archive" "$archive" || fail "The download failed."
    else
        fail "Install curl or wget first."
    fi
    mkdir "$work/new"
    tar -xzf "$work/archive" -C "$work/new" --strip-components=1 || fail "The download is damaged."
    [ -f "$work/new/lib/artemis/cli.py" ] || fail "The download doesn't contain Artemis."
    : >"$work/new/$marker"
    [ ! -e "$program" ] || mv "$program" "$work/old"
    mv "$work/new" "$program"
}

install() {
    if [ -e "$link" ] || [ -L "$link" ]; then
        ours || fail "$link is not from Artemis, so it was left alone. Move it away and try again."
    fi
    [ "$(uname -s)" = Linux ] || fail "Artemis needs Linux."
    command -v python3 >/dev/null 2>&1 || fail "Install Python 3.10 or newer first."
    python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || fail "Python 3.10 or newer is needed."
    [ -z "$piped" ] || download
    mkdir -p "$bin"
    ln -sfn "$source" "$link"
    echo "Installed $link"
    case ":$PATH:" in
        *":$bin:"*) ;;
        *) echo "$bin is not in your PATH. Add it, or run $link" ;;
    esac
    "$link" doctor || true
}

uninstall() {
    if ours; then
        rm "$link"
        echo "Removed $link. Your machines are still there. To delete them, use \"artemis remove\" first;"
        echo "to get the command back: curl -fsSL $address | sh"
    elif [ -e "$link" ] || [ -L "$link" ]; then
        fail "$link is not from Artemis, so it was left alone."
    else
        echo "Artemis is not installed in $bin."
    fi
    if [ -f "$program/$marker" ] && { [ -n "$piped" ] || [ "$here" = "$program" ]; }; then
        rm -rf "$program"
        echo "Removed $program."
    fi
}

# In a function, so that a download that breaks off runs nothing.
main() {
    : "${HOME:?HOME is not set}"
    program=$HOME/.local/lib/artemis
    marker=.from-install-sh
    bin=${XDG_BIN_HOME:-$HOME/.local/bin}
    link=$bin/artemis
    here=$(CDPATH='' cd "$(dirname "$0")" && pwd -P)
    if [ "${0##*/}" = install.sh ] && [ -f "$here/lib/artemis/cli.py" ]; then
        piped='' source=$here/artemis
    else
        piped=yes source=$program/artemis
    fi
    case ${1:-} in
        "") install ;;
        --uninstall) uninstall ;;
        *) echo "Usage: install.sh [--uninstall]" >&2; exit 2 ;;
    esac
}

main "$@"
