"""Container GPU selection without starting QEMU or touching /dev/kvm."""

import os
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class ContainerSettings(unittest.TestCase):
    def gpu_args(self, gpu, have_device=True):
        # Exercise the entrypoint's actual argument assembly, but not its root
        # setup, VM installation or shutdown. Simulate the render-device probe.
        script = (ROOT / "container/run.sh").read_text()
        start = script.index("case $name in ")
        end = script.index("for option in MEMORY CPUS RESOLUTION;", start)
        block = script[start:end]
        env = {"PATH": os.environ["PATH"], "HAS_RENDER_DEVICE": "yes" if have_device else "no"}
        if gpu is not None:
            env["GPU"] = gpu
        result = subprocess.run(
            ["bash", "-uo", "pipefail", "-c",
             'name=arch; compgen() { [ "$HAS_RENDER_DEVICE" = yes ]; };\n'
             + block + '\nprintf "ARG: %s\\n" "${settings[@]}"'],
            env=env, capture_output=True, text=True, check=True,
        )
        return [line.removeprefix("ARG: ") for line in result.stdout.splitlines() if line.startswith("ARG: ")]

    def test_yaml_false_is_off_on_gpu_host(self):
        for value in ("off", "False", "false", "FALSE"):
            with self.subTest(value=value):
                self.assertEqual(self.gpu_args(value), ["--gpu", "off"])

    def test_other_values_and_default_are_unchanged(self):
        for value, expected in ((None, "auto"), ("", "auto"), ("auto", "auto"),
                                ("venus", "venus"), ("native", "native"), ("true", "true")):
            with self.subTest(value=value):
                self.assertEqual(self.gpu_args(value), ["--gpu", expected])

    def test_missing_render_device_still_disables_gpu(self):
        self.assertEqual(self.gpu_args("auto", have_device=False), ["--gpu", "off"])
        self.assertEqual(self.gpu_args("False", have_device=False), ["--gpu", "off"])


if __name__ == "__main__":
    unittest.main()
