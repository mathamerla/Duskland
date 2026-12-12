import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[2] / ".github/scripts/security-history.sh"


class HistoryTests(unittest.TestCase):
    def test_empty_full_and_shallow_history(self):
        with tempfile.TemporaryDirectory() as name:
            repo = Path(name) / "repo"
            subprocess.run(["git", "init", "-q", str(repo)], check=True)

            def check(path):
                return subprocess.run(["bash", str(SCRIPT)], cwd=path, capture_output=True, text=True)

            self.assertNotEqual(check(repo).returncode, 0)
            env = {**os.environ, "GIT_AUTHOR_NAME": "Test", "GIT_COMMITTER_NAME": "Test",
                   "GIT_AUTHOR_EMAIL": "test@example.invalid", "GIT_COMMITTER_EMAIL": "test@example.invalid"}
            subprocess.run(["git", "-C", str(repo), "commit", "--allow-empty", "-qm", "Fixture"],
                           env=env, check=True)
            self.assertEqual(check(repo).returncode, 0)
            shallow = Path(name) / "shallow"
            subprocess.run(["git", "clone", "-q", "--depth", "1", repo.as_uri(), str(shallow)], check=True)
            result = check(shallow)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("shallow history rejected", result.stdout)


if __name__ == "__main__":
    unittest.main()
