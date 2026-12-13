"""Bootstrap the generated Maven wrapper without retrying Maven tests or checksum failures."""
from __future__ import annotations

import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[2]
ATTEMPTS = 4
TIMEOUT_SECONDS = 180
TRANSPORT_FAILURE = re.compile(r"^(?:wget|curl): Failed to fetch https://repo\.maven\.apache\.org/maven2/org/apache/maven/apache-maven/[^\s]+$", re.MULTILINE)


def invoke(root: Path) -> tuple[int, str]:
    # Start a separate process group so a timeout cannot leave a downloader running.
    with subprocess.Popen(
        ["./mvnw", "-v"], cwd=root, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True, errors="replace", start_new_session=True,
    ) as process:
        try:
            output, _ = process.communicate(timeout=TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            output, _ = process.communicate()
            # An ambiguous timeout is not permission to repeat an unknown operation.
            return 124, output + "\nMaven wrapper bootstrap timed out\n"
        return process.returncode, output


def bootstrap(root: Path, *, runner=invoke, sleep=time.sleep) -> int:
    """Retry only the upstream wrapper's canonical Central download failure."""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            code, output = runner(root)
        except OSError as exc:
            print(f"Maven wrapper bootstrap unavailable: {exc}", file=sys.stderr)
            return 1
        print(output, end="", flush=True)
        if code == 0:
            return 0
        # Never retry checksum, extraction, Java startup or ambiguous errors.
        # The wrapper dies immediately on this exact transport diagnostic.
        lines = output.strip().splitlines()
        if code != 1 or not lines or not TRANSPORT_FAILURE.fullmatch(lines[-1]):
            return code if 0 < code < 126 else 1
        if attempt == ATTEMPTS:
            return 1
        delay = attempt * 3
        print(f"Maven distribution download failed; retry {attempt + 1}/{ATTEMPTS} after {delay}s", flush=True)
        sleep(delay)
    return 1


class BootstrapContract(unittest.TestCase):
    url = "https://repo.maven.apache.org/maven2/org/apache/maven/apache-maven/9.9.9/apache-maven-9.9.9-bin.zip"

    def test_transient_transport_recovers(self):
        for client in ("curl", "wget"):
            with self.subTest(client=client):
                runner = Mock(side_effect=[(1, f"{client}: Failed to fetch {self.url}\n"), (0, "Apache Maven\n")])
                sleep = Mock()
                self.assertEqual(bootstrap(ROOT, runner=runner, sleep=sleep), 0)
                self.assertEqual(runner.call_count, 2)
                sleep.assert_called_once_with(3)

    def test_bounded_exhaustion(self):
        runner = Mock(return_value=(1, f"wget: Failed to fetch {self.url}\n"))
        sleep = Mock()
        self.assertEqual(bootstrap(ROOT, runner=runner, sleep=sleep), 1)
        self.assertEqual(runner.call_count, ATTEMPTS)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [3, 6, 9])

    def test_fail_closed(self):
        for output in (
            "Error: Maven distribution checksum failed\n",
            "failed to unzip\n",
            "curl: Failed to fetch https://example.invalid/artifact.zip\n",
            f"wget: Failed to fetch {self.url}\nchecksum failed\n",
            "Maven wrapper bootstrap timed out\n",
        ):
            runner = Mock(return_value=(1, output))
            sleep = Mock()
            self.assertNotEqual(bootstrap(ROOT, runner=runner, sleep=sleep), 0)
            runner.assert_called_once()
            sleep.assert_not_called()


if __name__ == "__main__":
    if sys.argv[1:] == ["--self-test"]:
        unittest.main(argv=[sys.argv[0]])
    elif not sys.argv[1:]:
        raise SystemExit(bootstrap(ROOT))
    else:
        raise SystemExit("usage: bootstrap_maven.py [--self-test]")
