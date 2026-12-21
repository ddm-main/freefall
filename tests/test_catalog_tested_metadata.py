import json

import httpx
import pytest

from freefall import catalog
from freefall.config import Config


@pytest.mark.parametrize(
    "metadata", [{"models": ["example/model"]}, {"models": {"openrouter": ["example/model", 123]}}]
)
def test_tested_metadata_never_crashes_catalog_or_marks_arbitrary_values(tmp_path, metadata):
    tested = tmp_path / "tested.json"
    tested.write_text(json.dumps(metadata), encoding="utf-8")
    rows = [{"id": "example/model"}, {"id": "123"}]
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json={"data": rows}))

    result = catalog.load("openrouter", Config(data_dir=str(tmp_path)), transport=transport, tested_path=tested)

    assert [m.id for m in result.models] == ["123", "example/model"]
    assert [m.id for m in result.models if m.tested] == (
        ["example/model"] if isinstance(metadata["models"], dict) else []
    )
