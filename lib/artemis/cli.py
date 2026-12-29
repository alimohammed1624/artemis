"""The artemis command."""

import argparse
import importlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time

from . import VERSION, qemu
from .config import GIB, Problem, names, say, set_default, share_directory, size
from .guest import Machine

APP_MODULES = ("apps", "windows", "remote", "export")


def machine_option(parser):
    """For commands whose own words come first, like "open PROGRAM"."""
    parser.add_argument("-m", "--machine", metavar="NAME", help="which machine, if you have several")


def name_argument(parser):
    parser.add_argument("name", nargs="?", metavar="NAME", help="which machine, if you have several")


def parser():
    top = argparse.ArgumentParser(prog="artemis", description="Linux VMs that share this computer's GPU.")
    top.add_argument("--version", action="version", version=f"artemis {VERSION}")
    commands = top.add_subparsers(dest="command", metavar="COMMAND", required=True)

    def add(name, handler, help, named=True, json=False):
        command = commands.add_parser(name, help=help, description=help)
        command.set_defaults(handler=handler)
        if named:
            name_argument(command)
        if json:
            command.add_argument("--json", action="store_true", help="print JSON, for scripts")
        return command

    command = add("create", create, "Make a machine, or continue one that was interrupted.")
    command.add_argument("--distro", choices=("arch", "ubuntu", "fedora"), help="which Linux to install (default: arch)")
    command.add_argument("--disk", type=number(10, 16384), metavar="GB", help="the largest size its disk can grow to (default: 100)")
    command.add_argument("--render-node", metavar="PATH", help="which GPU, like /dev/dri/renderD128 (default: the one with your screen)")
    command.add_argument("--skip-signature", action="store_true", help="accept an image by its checksum alone")
    hardware(command)
    command = add("start", start, "Turn a machine on.")
    command = add("stop", stop, "Shut a machine down.")
    command.add_argument("--force", action="store_true", help="cut its power instead; unsaved work is lost")
    add("status", status, "Show what a machine is doing and what it uses.", json=True)
    add("list", show_list, "List your machines.", named=False, json=True)
    command = add("settings", settings, "Show or change a machine's settings.", json=True)
    hardware(command)
    command.add_argument("--no-share", action="store_true", help="stop sharing a folder")
    command.add_argument("--sound", choices=("on", "off"), help="whether the machine has a sound card")
    command.add_argument("--default", action="store_true", help="make this the machine that commands mean without a NAME")
    command = add("remove", remove, "Delete a machine, after showing its files and asking.")
    command.add_argument("--yes", action="store_true", help="don't ask; needs the machine's NAME")
    command.add_argument("--images", action="store_true", help="delete downloaded images that no machine uses; without a NAME, only those")
    add("shell", shell, "Open a shell in a machine.")
    add("run", run, "Run a command in a machine: artemis run [NAME] -- COMMAND")
    add("doctor", doctor, "Check what this computer lacks, and which package has it.", named=False, json=True)
    for name in APP_MODULES:
        if module := app_module(name):
            module.register(commands)
    return top


def hardware(command):
    command.add_argument("--memory", type=number(1, 1024), metavar="GB", help="the most memory it can take; unused memory is given back")
    command.add_argument("--cpus", type=number(1, 255), metavar="N", help="how many CPUs it has")
    command.add_argument("--share", metavar="DIR", help="a folder on this computer that appears as ~/Shared in the machine")
    command.add_argument("--share-anyway", action="store_true", help="allow sharing your whole home directory")
    command.add_argument("--network", choices=("passt", "user"),
                         help="user is QEMU's own network, for computers without passt; the guest can then reach programs that listen only on this computer")
    command.add_argument("--gpu", choices=("auto", "venus", "native", "off"),
                         help="how it shares the GPU: auto picks native where the machine's drivers support it, otherwise venus")
    command.add_argument("--resolution", type=resolution, metavar="WxH", help="size of its screen (default: 1920x1080)")


def number(low, high):
    def parse(text):
        if not text.isdecimal() or not low <= int(text) <= high:
            raise argparse.ArgumentTypeError(f"use a whole number from {low} to {high}")
        return int(text)
    return parse


def resolution(text):
    match = re.fullmatch(r"(\d{3,5})x(\d{3,5})", text)
    if not match or not all(320 <= int(side) <= 16384 for side in match.groups()):
        raise argparse.ArgumentTypeError("use a size like 1920x1080")
    return [int(side) for side in match.groups()]


def app_module(name):
    """A module of the other half of Artemis, or None if it isn't there."""
    full = f"{__package__}.{name}"
    try:
        return importlib.import_module(full)
    except ModuleNotFoundError as error:
        if error.name != full:
            raise
        return None


# Commands. Modules are loaded when needed, which keeps "artemis run" quick.

def create(options):
    from . import create as maker
    maker.create(options)


def on(name):
    """The machine, turned on if it was off."""
    machine = Machine.load(name, finished=True)
    if not machine.running:
        say(f"Starting \"{machine.name}\"")
        machine.start()
        look_at_gpu(machine)
    return machine


def look_at_gpu(machine):
    """After the kind of GPU sharing was changed, check that it works."""
    if not machine.config.get("gpu_info"):
        from . import create as maker
        maker.check_gpu(machine)


def start(options):
    machine = Machine.load(options.name, finished=True)
    was = qemu.state(machine)
    if was == "paused":                 # the drive was full
        qemu.qmp(machine, "cont")
        time.sleep(0.5)
        if qemu.state(machine) == "paused":
            raise Problem(f"\"{machine.name}\" paused again. Free some space on the drive with {machine.dir}.")
    machine.start()
    if was == "off":
        look_at_gpu(machine)
    say(f"\"{machine.name}\" {'was already on' if was == 'running' else 'is on'}.")


def stop(options):
    machine = Machine.load(options.name)
    was = machine.running
    machine.stop(force=options.force)
    say(f"\"{machine.name}\" {'is off' if was else 'was already off'}.")


def summary(machine):
    config, state = machine.config, qemu.state(machine)
    if state == "running" and not machine.ready:
        state = "unfinished"
    disk = machine.dir / "disk.qcow2"
    running = config.get("running", {}) if state != "off" else {}
    limits = {key: running.get(key, config[key]) for key in ("memory", "cpus")}
    pending_limits = {key: config[key] for key, value in limits.items() if value != config[key]}
    return {
        "name": machine.name, "state": state, "ready": machine.ready, "distro": config.get("distro"),
        "gpu": config.get("gpu"), "gpu_mode": config.get("gpu_mode"), **{f"gpu_{key}": value for key, value in config.get("gpu_info", {}).items()},
        "memory_limit": limits["memory"] * GIB, "memory_used": qemu.memory_used(machine), "cpus": limits["cpus"],
        "pending_limits": pending_limits,
        "disk_limit": config["disk"] * GIB, "disk_used": disk.stat().st_blocks * 512 if disk.exists() else 0,
        "share": config.get("share"), "resolution": config["resolution"], "sound": config.get("sound", True),
        "render_node": config.get("render_node"), "ssh_port": config.get("ssh_port") if state != "off" else None,
        "forwards": config.get("forwards", []), "restart_needed": pending(machine), "directory": str(machine.dir),
    }


def pending(machine):
    """Whether settings were changed since it was turned on."""
    now = machine.config.get("running", {})
    return machine.running and any(now[key] != machine.config.get(key) for key in now if key != "passt")


def status(options):
    found = summary(Machine.load(options.name))
    if options.json:
        print(json.dumps(found, indent=2))
        return
    used = f"{size(found['memory_used'])} of at most {size(found['memory_limit'])}" if found["memory_used"] is not None else f"at most {size(found['memory_limit'])}"
    lines = [("Machine", f"{found['name']} ({found['distro']}), {found['state']}"),
             ("GPU", {"off": "off"}.get(found["gpu_mode"], f"{found.get('gpu_vulkan') or 'not checked yet'} ({found['gpu_mode']})")),
             ("Memory", used), ("CPUs", found["cpus"]),
             ("Disk", f"{size(found['disk_used'])} of at most {size(found['disk_limit'])}"),
             ("Shared", f"{found['share']} as ~/Shared" if found["share"] else "no folder")]
    lines += [("Port", f"127.0.0.1:{entry['host']} ({entry['proto']}) to {entry['guest']} in the machine") for entry in found["forwards"]]
    for label, text in lines:
        print(f"{label + ':':9}{text}")
    if "memory" in found["pending_limits"]:
        print(f"Pending memory: {found['pending_limits']['memory']} GB")
    if "cpus" in found["pending_limits"]:
        print(f"Pending CPUs: {found['pending_limits']['cpus']}")
    if found["restart_needed"]:
        print("Changed settings apply after: artemis stop, artemis start")


def show_list(options):
    found = [summary(Machine(name)) for name in names()]
    if options.json:
        print(json.dumps(found, indent=2))
        return
    if not found:
        say("There is no machine yet. Create one with: artemis create")
        return
    rows = [("NAME", "STATE", "LINUX", "GPU", "MEMORY", "DISK")]
    rows += [(item["name"], item["state"], item["distro"], item["gpu_mode"],
              f"{size(item['memory_used']) if item['memory_used'] is not None else '-'} / {size(item['memory_limit'])}", size(item["disk_used"])) for item in found]
    widths = [max(len(row[column]) for row in rows) for column in range(len(rows[0]))]
    for row in rows:
        print("  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip())


def settings(options):
    from . import create as maker
    machine = Machine.load(options.name, finished=True)
    changes = {key: getattr(options, key) for key in ("memory", "cpus", "resolution") if getattr(options, key)}
    if options.share and options.no_share:
        raise Problem("Use either --share or --no-share.")
    if options.share:
        if not qemu.virtiofsd():
            raise Problem("Sharing a folder needs virtiofsd. Install the package virtiofsd.")
        changes |= {"share": share_directory(options.share, options.share_anyway), "share_anyway": options.share_anyway}
    if options.no_share:
        changes["share"] = None
    if options.network:
        changes["network"] = options.network
    if options.sound:
        changes["sound"] = options.sound == "on"
    if options.gpu:
        if options.gpu == "native" and machine.config.get("native_works") is not True:
            raise Problem(f"{machine.name} has no native driver for a shared GPU. Use --gpu auto or --gpu venus.")
        node = machine.config.get("render_node") or (maker.pick_render_node(None) if options.gpu != "off" else None)
        # One made without the native driver, or without a GPU, was never asked: use what surely works.
        works = machine.config.get("native_works", False)
        changes |= {"gpu": options.gpu, "gpu_mode": maker.mode_for(options.gpu, node, works), "render_node": node}
        if changes["gpu_mode"] != machine.config.get("gpu_mode"):
            changes["gpu_info"] = {}
    if options.default:
        set_default(machine.name)
        say(f"Commands without a name now mean \"{machine.name}\".")
    if changes:
        machine.save(**changes)
        say(f"Saved.{' It applies after: artemis stop ' + machine.name + ', artemis start ' + machine.name if pending(machine) else ''}")
    if options.json or not (changes or options.default):
        shown = {key: machine.config.get(key) for key in ("memory", "cpus", "disk", "gpu", "gpu_mode", "render_node", "resolution", "share", "sound", "network")}
        if options.json:
            print(json.dumps(shown, indent=2))
        else:
            for key, value in shown.items():
                if isinstance(value, bool):
                    text = "on" if value else "off"
                elif value is None:
                    text = "none"
                elif isinstance(value, list):
                    text = "x".join(map(str, value))
                else:
                    text = value
                print(f"{key + ':':13}{text}{' GB' if key in ('memory', 'disk') else ''}")


def remove(options):
    from . import images
    if options.name or not options.images:
        if options.yes and not options.name:
            raise Problem("Name the machine to delete without being asked: artemis remove NAME --yes")
        remove_machine(Machine.load(options.name), options.yes)
    left = images.unused()
    if options.images:
        for path in left:
            images.delete(path)
            say(f"Deleted {path}")
        if not left:
            say("There are no unused images.")
    elif left:
        say(f"Kept {size(sum(path.stat().st_size for path in left))} of downloaded images for the next machine. "
            "To delete them too: artemis remove --images")


def remove_machine(machine, yes):
    print(f"This deletes the machine \"{machine.name}\" with everything in it:")
    for path in sorted(machine.dir.iterdir()):
        used = sum(file.lstat().st_blocks * 512 for file in (path, *path.rglob("*"))) if path.is_dir() else path.lstat().st_blocks * 512
        print(f"  {path}  {size(used)}")
    if machine.config.get("share"):
        print(f"The shared folder {machine.config['share']} stays.")
    if machine.running:
        print("It is on, and its power will be cut.")
    if not yes:
        if not sys.stdin.isatty():
            raise Problem(f"Nothing was deleted. To delete without being asked: artemis remove {machine.name} --yes")
        if input("Delete it? [y/N] ").strip().lower() not in ("y", "yes"):
            raise Problem("Nothing was deleted.")
    with machine.lock(wait=10):
        qemu.stop(machine, force=True)
        # QEMU's lock on the disk also tells of one that this command doesn't know about.
        disk = machine.dir / "disk.qcow2"
        if disk.exists():
            qemu.wait_disk(disk, 20)
        if export := app_module("export"):
            export.forget(machine.name)         # its entries in the application menu
        runtime = machine.runtime
        shutil.rmtree(machine.dir)
        shutil.rmtree(runtime, ignore_errors=True)
    say(f"Deleted \"{machine.name}\".")


def shell(options):
    machine = on(options.name)
    return subprocess.run([*machine.ssh_argv("-t")]).returncode


def run(options):
    if not options.rest:
        raise Problem("Say what to run after two hyphens: artemis run -- COMMAND")
    machine = on(options.name)
    terminal = ["-t"] if sys.stdin.isatty() and sys.stdout.isatty() else []
    return subprocess.run([*machine.ssh_argv(*terminal), shlex.join(options.rest)]).returncode


def doctor(options):
    from . import doctor as checker
    found = checker.checks()
    command = checker.install_command(found)
    bad = any(item["required"] in (True, "gpu", "passt") and not item["ok"] for item in found)
    if options.json:
        print(json.dumps({"ok": not bad, "checks": found, "install": command}, indent=2))
        return int(bad)
    for item in found:
        mark = "ok" if item["ok"] else "MISSING" if item["required"] in (True, "gpu", "passt") else "optional"
        print(f"{mark:10}{item['name']}" + (f": {item['advice']}" if item["advice"] else ""))
    for gpu in qemu.render_nodes():
        print(f"{'':10}{gpu['node']} ({gpu['driver']}): {'native contexts and Venus' if qemu.supports_native(gpu['node']) else 'Venus'}")
    if command:
        print(f"Install what is missing with: {command}")
    return int(bad)


def main(argv=None):
    """Handlers get the parsed options and return an exit code or None. What
    follows "--" is in options.rest."""
    argv = list(sys.argv[1:] if argv is None else argv)
    rest = []
    if "--" in argv:
        split = argv.index("--")
        argv, rest = argv[:split], argv[split + 1:]
    options = parser().parse_args(argv)
    options.rest = rest
    try:
        code = options.handler(options) or 0
        sys.stdout.flush()
        return code
    except Problem as problem:
        print(f"artemis: {problem}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("artemis: Stopped.", file=sys.stderr)
        return 130
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())      # the reader, like "head", has left
        return 1
    except (OSError, subprocess.SubprocessError) as error:
        print(f"artemis: {error}", file=sys.stderr)
        return 1
