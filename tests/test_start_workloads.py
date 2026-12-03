import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "testbed" / "start_workloads.sh"

pytestmark = pytest.mark.skipif(shutil.which("jq") is None or shutil.which("bash") is None, reason="needs bash and jq")


def metric_ready(metrics: Path, tenant: str, metric: str) -> bool:
    # Run the script's own metric_ready function against a metrics file.
    body = re.search(r"^metric_ready\(\) \{.*?^\}", SCRIPT.read_text(), re.DOTALL | re.MULTILINE).group(0)
    rc = subprocess.run(["bash", "-c", f'METRICS="$1"\n{body}\nmetric_ready "$2" "$3"', "_", str(metrics), tenant, metric], check=False).returncode
    return rc == 0


def window(tenants: dict) -> str:
    # The shape the collector writes: one WindowMetrics per line, tenants nested.
    return json.dumps({"window": 7, "tenants": tenants, "host": {"cpu_util": 0.3}, "latency_hist": None}) + "\n"


def test_metric_ready_reads_the_tenants_object_of_the_last_line(tmp_path):
    m = tmp_path / "metrics.jsonl"
    m.write_text(window({"t1": {"p99_us": 1200.0}}) + window({"t1": {"p99_us": 1200.0, "wr_p99_us": 41.5}, "t2": {"batch_ops_s": 900.0}, "t3": {"net_gbps": 0.49}}))
    assert metric_ready(m, "t1", "wr_p99_us")
    assert metric_ready(m, "t2", "batch_ops_s")
    assert metric_ready(m, "t3", "net_gbps")


def test_metric_ready_is_false_for_missing_null_or_non_numeric_values(tmp_path):
    m = tmp_path / "metrics.jsonl"
    m.write_text(window({"t1": {"wr_p99_us": 41.5}}) + window({"t1": {"p99_us": 1200.0, "wr_p99_us": None}, "t3": {"net_gbps": "0.49"}}))
    assert not metric_ready(m, "t1", "wr_p99_us")
    assert not metric_ready(m, "t2", "batch_ops_s")
    assert not metric_ready(m, "t3", "net_gbps")


def test_metric_ready_ignores_a_top_level_tenant_key(tmp_path):
    # The shape the first version looked for; the collector never writes it.
    m = tmp_path / "metrics.jsonl"
    m.write_text(json.dumps({"t1": {"wr_p99_us": 41.5}}) + "\n")
    assert not metric_ready(m, "t1", "wr_p99_us")


def test_metric_ready_is_false_without_a_metrics_file(tmp_path):
    assert not metric_ready(tmp_path / "nope.jsonl", "t1", "wr_p99_us")
