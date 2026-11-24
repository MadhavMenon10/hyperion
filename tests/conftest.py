import pytest

from hyperion.catalog import load_catalog
from hyperion.models import Goal, Task, TenantSpec
from hyperion.state import EpisodeState


@pytest.fixture
def task() -> Task:
    return Task(
        scenario_id="D2",
        description="T1 latency degraded",
        goal=Goal(tenant="t1", metric="p99_us", direction="minimize"),
        tenants={
            "t1": TenantSpec(vcpus=2, role="memcached"),
            "t2": TenantSpec(vcpus=1, role="batch"),
            "t3": TenantSpec(vcpus=1, role="network"),
        },
    )


@pytest.fixture
def catalog():
    return load_catalog()


@pytest.fixture
def state(task) -> EpisodeState:
    st = EpisodeState(task)
    eid = st.add_evidence("snapshot_metrics", {}, {"t1": {"p99_us": 900}})
    st.upsert_hypothesis("t1 and t2 share a CPU", "cpu", "open", [eid])
    return st
