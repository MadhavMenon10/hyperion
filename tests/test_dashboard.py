import base64
import hashlib
import re
from pathlib import Path

PAGE = (Path(__file__).resolve().parents[1] / "dashboard" / "index.html").read_text(encoding="utf-8")


def test_the_dashboard_only_runs_its_own_script():
    script = re.search(r"<script>(.*?)</script>", PAGE, re.DOTALL)
    policy = re.search(r'http-equiv="Content-Security-Policy" content="([^"]+)"', PAGE)
    assert script and policy and PAGE.index("Content-Security-Policy") < PAGE.index("<script>")
    digest = base64.b64encode(hashlib.sha256(script.group(1).encode()).digest()).decode()
    rules = dict(part.strip().split(" ", 1) for part in policy.group(1).split(";"))
    assert rules["script-src"] == f"'sha256-{digest}'", f"the script changed: set script-src to 'sha256-{digest}' in dashboard/index.html"
    assert rules["connect-src"] == "'self'" and rules["default-src"] == "'none'"


def test_the_dashboard_has_no_inline_handlers():
    assert not re.search(r"<[a-z][^>]*\son[a-z]+=", PAGE)
