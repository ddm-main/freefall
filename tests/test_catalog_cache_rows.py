"""Only well-formed saved model lists can answer a request or provide an offline fallback."""

import json

import httpx
import pytest

from freefall import catalog
from freefall.config import Config

MODEL = {"id": "saved", "name": "Saved", "vision": True, "tools": True, "context": 4096}


def saved(tmp_path, rows):
    cfg = Config(data_dir=str(tmp_path))
    path = catalog.cache_path(cfg, "openrouter")
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"fetched_at": 100, "models": rows}), encoding="utf-8")
    return cfg


@pytest.mark.parametrize(
    "rows",
    [
        {},
        [MODEL, {**MODEL, "id": ["bad"]}],
        [{**MODEL, "id": "  "}],
        [{**MODEL, "name": None}],
        [{**MODEL, "vision": "false"}],
        [{**MODEL, "tools": "false"}],
        [{**MODEL, "context": True}],
        [{**MODEL, "context": -1}],
    ],
)
def test_bad_cache_is_refreshed_and_repaired(tmp_path, rows):
    cfg = saved(tmp_path, rows)
    calls = []

    def fetch(request):
        calls.append(request)
        return httpx.Response(200, json={"data": [{"id": "fresh"}]})

    transport = httpx.MockTransport(fetch)
    fresh = catalog.load("openrouter", cfg, now=lambda: 101, transport=transport)
    again = catalog.load("openrouter", cfg, now=lambda: 102, transport=transport)
    assert fresh.source == "network" and again.source == "cache"
    assert len(calls) == 1
    assert [m.id for m in again.models] == ["fresh"]
    assert not again.filtered(vision=True, tools=True)


def test_bad_capability_flags_are_not_an_offline_fallback(tmp_path):
    cfg = saved(tmp_path, [{**MODEL, "vision": "false"}])
    offline = httpx.MockTransport(lambda _: httpx.Response(503))
    with pytest.raises(catalog.CatalogError, match="no cached copy"):
        catalog.load("openrouter", cfg, now=lambda: 101 + catalog.TTL_S, transport=offline)


def test_valid_empty_catalog_is_still_a_cache_hit(tmp_path):
    cfg = saved(tmp_path, [])
    offline = httpx.MockTransport(lambda _: pytest.fail("unexpected refresh"))
    hit = catalog.load("openrouter", cfg, now=lambda: 101, transport=offline)
    assert hit.source == "cache" and hit.models == []
