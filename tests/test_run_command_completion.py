import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path


class AgentCompletionTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Requires Windows file sharing")
    def test_waits_for_an_exclusively_locked_result(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            child = """
import _winapi
import time

handle = _winapi.CreateFile('result.json', _winapi.GENERIC_WRITE, 0, 0, 2, 0, 0)
try:
    _winapi.WriteFile(handle, b'{"summary":"done"}')
    time.sleep(1.5)
finally:
    _winapi.CloseHandle(handle)
"""
            harness = (
                "import json,sys; from pathlib import Path; import app; "
                "root=Path(sys.argv[1]); "
                "result=app.run_command([sys.executable,'-c',sys.argv[2]], "
                "root,root/'agent.log',10,completion_file=root/'result.json',completion_grace=0.1); "
                "print(json.dumps(result))"
            )
            env = {**os.environ, "STUDIO_DATA": str(root / "studio-data")}
            completed = subprocess.run(
                [sys.executable, "-c", harness, str(root), child],
                cwd=Path(__file__).resolve().parents[1], env=env,
                capture_output=True, text=True, timeout=8, check=True,
            )
            self.assertEqual(json.loads(completed.stdout), {"summary": "done"})

    def test_valid_completion_file_finishes_a_hung_agent_process(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            harness = (
                "import json,sys,time; from pathlib import Path; import app; "
                "root=Path(sys.argv[1]); result=root/'result.json'; "
                "child=\"import json,pathlib,time;pathlib.Path('result.json').write_text("
                "json.dumps({'summary':'done'}),encoding='utf-8');time.sleep(30)\"; "
                "started=time.monotonic(); "
                "app.run_command([sys._base_executable,'-c',child],root,root/'agent.log',10,"
                "completion_file=result,completion_grace=0.1); "
                "print(json.dumps({'elapsed':time.monotonic()-started,"
                "'summary':json.loads(result.read_text(encoding='utf-8'))['summary']}))"
            )
            env = os.environ.copy()
            env["STUDIO_DATA"] = str(root / "studio-data")
            started = time.monotonic()
            completed = subprocess.run(
                [sys.executable, "-c", harness, str(root)],
                cwd=Path(__file__).resolve().parents[1], env=env,
                capture_output=True, text=True, timeout=8, check=True,
            )
            self.assertLess(time.monotonic() - started, 5)
            payload = json.loads(completed.stdout.strip().splitlines()[-1])
            self.assertLess(payload["elapsed"], 5)
            self.assertEqual(payload["summary"], "done")


if __name__ == "__main__":
    unittest.main()
