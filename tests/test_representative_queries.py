"""GAIA's sample requests (representative_queries.json): one list per capability it sells, 2-5 plain-text strings of
3-160 characters, published on every manifest tool (oracle_core.OracleSpec.representative_queries)."""
import json
from pathlib import Path

from gaia.capabilities import GatewayRuntime, build_spec


def test_every_capability_has_two_to_five_sample_requests(tmp_path):
    data = json.loads((Path(__file__).resolve().parents[1] / "gaia" / "representative_queries.json").read_text())
    queries = {k: v for k, v in data.items() if not k.startswith("_")}
    spec = build_spec(GatewayRuntime(key_dir=str(tmp_path)))
    # Live relays switch on by configuration; the file covers every capability GAIA can sell.
    assert {c.capability_id for c in spec.capabilities} <= set(queries)
    assert spec.representative_queries == queries
    for cid, items in queries.items():
        assert 2 <= len(items) <= 5, cid
        assert len({q.casefold() for q in items}) == len(items), cid
        assert all(3 <= len(q) <= 160 and "://" not in q and "<" not in q for q in items), cid
