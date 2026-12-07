import atexit
import os
import shutil
import tempfile
from pathlib import Path


# Guard against a test module importing app before its own fixture has selected a
# disposable data directory.  Tests must never open the user's live Studio DB.
_TEST_DATA = Path(tempfile.mkdtemp(prefix="zaoq-test-suite-"))
os.environ.setdefault("STUDIO_DATA", str(_TEST_DATA))
atexit.register(shutil.rmtree, _TEST_DATA, ignore_errors=True)
