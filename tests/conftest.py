import os
import shutil
import tempfile

import pytest

_tmp = tempfile.mkdtemp(prefix="agency-test-")
os.environ["AGENCY_DATA_DIR"] = os.path.join(_tmp, "data")
os.environ["AGENCY_SECRETS_DIR"] = os.path.join(_tmp, "secrets")
os.environ.pop("ANTHROPIC_API_KEY", None)  # tests never call the Claude API


@pytest.fixture(autouse=True)
def fresh_db():
    from app import agents, config, db
    shutil.rmtree(config.DATA_DIR, ignore_errors=True)
    db.init()
    db.set_setting("dry_run", True)
    db.set_setting("publishing_paused", False)
    db.set_setting("auto_mode", False)
    agents.load()
    yield
