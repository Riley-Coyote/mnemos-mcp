"""Standing memories' origins reach the startup context, full or light."""

import pytest

from mnemos.attribution import bind_origin
from mnemos.simple_runtime import MnemosRuntime


@pytest.mark.parametrize("wake", ["full", "light"])
def test_standing_origins_reach_startup_context(tmp_path, monkeypatch, wake):
    monkeypatch.setenv("MNEMOS_WAKE", wake)
    runtime = MnemosRuntime(
        db_path=str(tmp_path / "memory.db"), use_dedicated_model=False
    )
    try:
        with bind_origin(
            {
                "thread_id": "standing-source-thread",
                "project_id": "project-review",
                "project_name": "Attribution review",
                "thread_title": "Standing source",
            }
        ):
            runtime.capture(
                "Keep published source references with repository decisions.",
                standing=True,
            )
        packet = runtime.context()
        assert "project=Attribution review (project-review)" in packet
        assert "task=Standing source (standing-source-thread)" in packet
    finally:
        runtime.close()
