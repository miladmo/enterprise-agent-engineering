"""Exercise the CI shell block with in-process shell stubs, never Docker/HTTP."""

import os
import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TOKEN = "ci-synthetic-operator-token-123456"


def find_bash():
    bash = shutil.which("bash")
    if bash:
        return bash
    git = shutil.which("git")
    if git:
        candidate = Path(git).resolve().parent.parent / "bin" / "bash.exe"
        if candidate.is_file():
            return str(candidate)
    return None


def smoke_step():
    lines = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8").splitlines()
    start = lines.index("      - name: Run loopback-only container smoke")
    end = next((index for index in range(start + 1, len(lines))
                if lines[index].strip() and not lines[index].startswith("        ")), len(lines))
    step = lines[start:end]
    run = step.index("        run: |")
    body = step[run + 1:]
    if any(line.strip() and not line.startswith("          ") for line in body):
        raise AssertionError("Unexpected indentation in the container smoke shell block")
    return "\n".join(step), "\n".join(line[10:] for line in body) + "\n"


STUBS = r'''
exec 3>&1
# Once unset, SECONDS is an ordinary variable: only the stubs advance it.
unset SECONDS
SECONDS=0
health_calls=0
read -r -a health_codes <<< "$HEALTH_CODES"
record() {
  printf 'TRACE\t%s\t%s' "$1" "$SECONDS" >&3
  shift
  printf '\t%s' "$@" >&3
  printf '\n' >&3
}
docker() {
  record docker "$@"
  case "$1" in
    run) return "$START_RC" ;;
    logs) printf 'synthetic container failure details\n'; return "$LOG_RC" ;;
    rm) return "$REMOVE_RC" ;;
    *) return 99 ;;
  esac
}
curl() {
  record curl "$@"
  local url="${!#}" max_time=0 previous="" argument
  for argument in "$@"; do
    if [[ "$previous" == --max-time ]]; then max_time="$argument"; fi
    previous="$argument"
  done
  case "$url" in
    http://127.0.0.1:8080/healthz)
      local index=$health_calls
      if (( index >= ${#health_codes[@]} )); then index=$((${#health_codes[@]} - 1)); fi
      health_calls=$((health_calls + 1))
      if [[ "$ADVANCE_TIMEOUT" == 1 ]]; then SECONDS=$((SECONDS + max_time)); fi
      return "${health_codes[$index]}" ;;
    http://127.0.0.1:8080/api/state) return "$STATE_RC" ;;
    http://127.0.0.1:8080/api/run) return "$POST_RC" ;;
    *) return 99 ;;
  esac
}
sleep() {
  record sleep "$@"
  SECONDS=$((SECONDS + $1))
}
'''


class ContainerSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bash = find_bash()
        if cls.bash is None:
            raise unittest.SkipTest("Bash is required to exercise the CI shell block")
        cls.step, cls.script = smoke_step()

    def run_smoke(self, *, health=(0,), start=0, state=0, post=0, logs=0, remove=0, advance=False):
        env = os.environ.copy()
        for key in ("BASH_ENV", "ENV"):
            env.pop(key, None)
        # All commands used by the block are shell functions or builtins. An
        # accidental external command cannot reach a real Docker daemon/curl.
        env.update(PATH="", HEALTH_CODES=" ".join(map(str, health)), START_RC=str(start),
                   STATE_RC=str(state), POST_RC=str(post), LOG_RC=str(logs), REMOVE_RC=str(remove),
                   ADVANCE_TIMEOUT="1" if advance else "0")
        result = subprocess.run([self.bash, "--noprofile", "--norc", "-s"],
                                input=STUBS + self.script, text=True, capture_output=True,
                                # Allow Git Bash's Windows startup overhead;
                                # readiness time itself uses the stubbed clock.
                                env=env, cwd=ROOT, timeout=15)
        events = []
        for line in result.stdout.splitlines():
            if line.startswith("TRACE\t"):
                _, kind, seconds, *arguments = line.split("\t")
                events.append((kind, int(seconds), arguments))
        self.assertTrue(events, result.stderr)
        return result, events

    def curl_calls(self, events, path):
        return [(seconds, args) for kind, seconds, args in events
                if kind == "curl" and args[-1] == "http://127.0.0.1:8080" + path]

    def assert_cleanup(self, events, *, failed):
        docker = [args for kind, _, args in events if kind == "docker"]
        self.assertEqual(docker[-1], ["rm", "-f", "eae-ci"])
        self.assertEqual(sum(args[0] == "rm" for args in docker), 1)
        if failed:
            self.assertEqual(docker[-2], ["logs", "eae-ci"])
        else:
            self.assertFalse(any(args[0] == "logs" for args in docker))

    def test_refused_connection_and_reset_recover_without_repeating_mutation(self):
        result, events = self.run_smoke(health=(7, 56, 0))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.curl_calls(events, "/healthz")), 3)
        self.assertEqual(len(self.curl_calls(events, "/api/state")), 1)
        self.assertEqual(len(self.curl_calls(events, "/api/run")), 1)
        self.assert_cleanup(events, failed=False)

    def test_permanent_resets_and_timeouts_stop_at_readiness_deadline(self):
        for code, advance in ((56, False), (28, True)):
            with self.subTest(code=code):
                result, events = self.run_smoke(health=(code,), advance=advance)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("within 30 seconds", result.stderr)
                self.assertIn("synthetic container failure details", result.stderr)
                calls = self.curl_calls(events, "/healthz")
                self.assertLessEqual(len(calls), 30)
                for seconds, args in calls:
                    timeout = int(args[args.index("--max-time") + 1])
                    self.assertGreater(timeout, 0)
                    self.assertLessEqual(timeout, min(3, 30 - seconds))
                    self.assertEqual(int(args[args.index("--connect-timeout") + 1]), timeout)
                self.assertFalse(self.curl_calls(events, "/api/state"))
                self.assertFalse(self.curl_calls(events, "/api/run"))
                self.assertLessEqual(events[-1][1], 31)
                self.assert_cleanup(events, failed=True)

    def test_state_failure_preserves_exit_status_and_skips_mutation(self):
        result, events = self.run_smoke(state=22)
        self.assertEqual(result.returncode, 22, result.stderr)
        self.assertEqual(len(self.curl_calls(events, "/api/state")), 1)
        self.assertFalse(self.curl_calls(events, "/api/run"))
        self.assert_cleanup(events, failed=True)

    def test_post_reset_is_not_retried_and_preserves_exit_status(self):
        result, events = self.run_smoke(post=56)
        self.assertEqual(result.returncode, 56, result.stderr)
        self.assertEqual(len(self.curl_calls(events, "/api/run")), 1)
        self.assertIn("synthetic container failure details", result.stderr)
        self.assert_cleanup(events, failed=True)

    def test_logging_and_cleanup_failures_do_not_mask_original_failure(self):
        result, events = self.run_smoke(post=56, logs=17, remove=18)
        self.assertEqual(result.returncode, 56, result.stderr)
        self.assert_cleanup(events, failed=True)

    def test_startup_failure_also_logs_and_cleans_up_without_http(self):
        result, events = self.run_smoke(start=125)
        self.assertEqual(result.returncode, 125, result.stderr)
        self.assertFalse(any(kind == "curl" for kind, _, _ in events))
        self.assert_cleanup(events, failed=True)

    def test_loopback_authentication_and_http_failure_checks_are_preserved(self):
        result, events = self.run_smoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("        shell: bash", self.step)
        self.assertIn("        timeout-minutes: 2", self.step)
        start = next(args for kind, _, args in events if kind == "docker" and args[0] == "run")
        self.assertEqual(start[start.index("-p") + 1], "127.0.0.1:8080:8080")
        self.assertEqual(start[start.index("-e") + 1], "EAE_OPERATOR_TOKEN=" + TOKEN)
        for path in ("/healthz", "/api/state", "/api/run"):
            _, args = self.curl_calls(events, path)[0]
            self.assertIn("--fail", args)
            self.assertGreater(int(args[args.index("--max-time") + 1]), 0)
            self.assertNotIn("--insecure", args)
            if path != "/healthz":
                self.assertIn("Authorization: Bearer " + TOKEN, args)
                self.assertFalse(any(arg.startswith("--retry") for arg in args))
        post = self.curl_calls(events, "/api/run")[0][1]
        self.assertIn("Content-Type: application/json", post)
        self.assertEqual(post[post.index("--data") + 1], "{}")
        self.assert_cleanup(events, failed=False)


if __name__ == "__main__":
    unittest.main()
