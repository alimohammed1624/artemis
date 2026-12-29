#!/bin/bash
# The container's program. Without arguments it installs the machine if there is none,
# turns it on and opens its desktop. With arguments it is the artemis command, as in
#   docker compose exec artemis artemis shell
set -uo pipefail

# Docker starts this as root, and QEMU shouldn't run as root. So an ordinary user takes
# over: the owner of the shared folder, or 1000. In rootless Podman, root is only you.
read -r _ outside _ </proc/self/uid_map
if [ "$(id -u)" = 0 ] && [ "$outside" = 0 ]; then
    owner=$(stat -c %u:%g /shared 2>/dev/null)
    case $owner in ""|0:*) owner=1000:1000 ;; esac
    uid=${owner%:*} gid=${owner#*:}
    getent passwd "$uid" >/dev/null || echo "user$uid:x:$uid:$gid::/data:/bin/bash" >>/etc/passwd
    [ "$(stat -c %u:%g /data)" = "$owner" ] || chown -R "$owner" /data
    # The groups that may use the devices have other numbers on every computer.
    groups=$(stat -c %g /dev/kvm /dev/dri/renderD* 2>/dev/null | sort -u | paste -sd,)
    exec setpriv --reuid "$uid" --regid "$gid" --groups "${groups:-$gid}" "$0" "$@"
fi

artemis=/opt/artemis/artemis
[ $# = 0 ] || exec $artemis "$@"

name=${DISTRO:-arch}
begun=/data/$name.begun                 # what an unfinished machine was begun with
stopping='' busy='' installing=''
trap 'stopping=yes; [ -z "$busy" ] || kill "$busy" 2>/dev/null' TERM INT

ready() { $artemis status "$name" --json 2>/dev/null | grep -q '"ready": true'; }

shut_down() {
    [ -z "$busy" ] || wait "$busy"
    if [ -n "$stopping" ] && [ -n "$installing" ] && ! ready; then
        # It may refuse to shut down while it installs packages. It holds nothing of yours yet.
        echo "Stopped. The installation starts over next time, without the download." >&2
        rm -f "$begun"
        $artemis stop "$name" --force 2>/dev/null
    elif pgrep -x artemis-vm >/dev/null; then
        echo "Shutting the machine down." >&2
        $artemis stop "$name" || $artemis stop "$name" --force
    fi
    exit "$1"
}

# Bash handles a signal only between commands, or while it waits for one like this.
run() {
    "$@" &
    busy=$!
    wait "$busy"
    local code=$?
    [ -z "$stopping" ] || shut_down 0
    busy=''
    return $code
}

fail() {
    echo "$1" >&2
    shut_down 1
}

# Adds to the messages of "artemis create" how far it is.
progress() {
    local line step=0 begin=$SECONDS
    while :; do
        if read -r -t 60 line; then
            case $line in
                Downloading*) step=1 ;;
                "Starting it for"*) step=2 ;;
                "Installing the GPU"*) step=3 ;;
                "Installing the desktop"*) step=4 ;;
                *"is ready. Try:"*) continue ;;          # that is for people without the container
                *) echo "$line"; continue ;;
            esac
            echo "Step $step of 4: $line"
        elif [ $? -gt 128 ]; then       # nothing was said for a minute
            line=$(du -h /data/images/*.part 2>/dev/null | cut -f 1)
            echo "        still at step $step, after $(((SECONDS - begin) / 60)) min${line:+, $line downloaded}"
        else
            return
        fi
    done
}

create() {
    local code log reader
    exec {log}> >(progress)
    reader=$!
    run $artemis create "$name" "$@" >&"$log" 2>&1
    code=$?
    exec {log}>&-
    wait "$reader"
    return $code
}

[ -r /dev/kvm ] && [ -w /dev/kvm ] || fail "There is no usable /dev/kvm in this container, and the machine needs it. Turn on virtualization
(AMD-V, SVM or VT-x) in your computer's firmware, and keep the line /dev/kvm in compose.yaml."
case $name in arch|ubuntu|fedora) ;; *) fail "DISTRO in compose.yaml must be arch, ubuntu or fedora, not \"$name\"." ;; esac
# YAML 1.1 parsers can turn an unquoted off into a boolean.
case ${GPU:-} in false|False|FALSE) GPU=off ;; esac
if ! compgen -G "/dev/dri/renderD*" >/dev/null; then
    [ "${GPU:-off}" = off ] || echo "There is no /dev/dri in this container, so the machine works without a GPU, which is slow."
    GPU=off
fi

settings=(--gpu "${GPU:-auto}")
for option in MEMORY CPUS RESOLUTION; do
    [ -z "${!option:-}" ] || settings+=("--${option,,}" "${!option}")
done
if [ -d /shared ]; then settings+=(--share /shared); else unshare=--no-share; fi

rm -rf "/tmp/artemis-$(id -u)"          # sockets from before a restart
if ready; then
    message=$($artemis settings "$name" "${settings[@]}" ${unshare:+"$unshare"} 2>&1) || fail "$message"
    echo "Turning the machine on."
    run $artemis start "$name" || fail "The machine didn't start."
else
    # passt needs rights that Docker withholds. Its advantage isn't needed here: the 127.0.0.1
    # that the machine can reach is the container's, not your computer's.
    begin=(--distro "$name" --network user "${settings[@]}" ${DISK:+--disk "$DISK"})
    # One that failed continues, unless it was begun with other settings.
    [ "$(cat "$begun" 2>/dev/null)" = "${begin[*]}" ] || $artemis remove "$name" --yes >/dev/null 2>&1
    echo "${begin[*]}" >"$begun"
    echo "Installing the machine. This happens once and takes a few minutes."
    installing=yes
    create "${begin[@]}" || fail "The installation stopped. To continue it: docker compose up -d
If the reason is the GPU, remove the line /dev/dri from compose.yaml first."
    installing=''
fi

while pgrep -x artemis-vm >/dev/null; do
    if ! pgrep -f "desktop .*--serve" >/dev/null; then      # the first time, or it was restarted
        if ! run $artemis desktop -m "$name" --json --published "${PORT:-7450}" >/tmp/address 2>/tmp/problem; then
            pgrep -x artemis-vm >/dev/null || break         # it was just being shut down
            fail "The desktop didn't open. $(cat /tmp/problem)"
        fi
        printf '\nThe desktop is ready. Open this address in Chrome, Edge or a similar browser on this computer:\n\n  %s\n\n%s\n' \
            "$(sed 's/.*"url": "//; s/".*//' /tmp/address)" "It contains the access code, so don't share it. It changes at every start."
    fi
    run sleep 2
done
echo "The machine was shut down. To turn it on again: docker compose up -d"
