"""deploy/open-meteo-prune: only superseded chunks go."""

import importlib.util
import os
import time
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "deploy" / "open-meteo-prune" / "open-meteo-prune.py"
spec = importlib.util.spec_from_file_location("open_meteo_prune", SCRIPT)
prune = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prune)


def put(path, days_old):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    stamp = time.time() - days_old * 86400
    os.utime(path, (stamp, stamp))


def test_only_old_chunks_beyond_the_newest_two_are_deleted(tmp_path, capsys):
    live, stopped = tmp_path / "dwd_icon" / "temperature_2m", tmp_path / "cams_europe" / "birch_pollen"
    for number, age in ((98, 40), (99, 20), (100, 10), (101, 0)):
        put(live / f"chunk_{number}.om", age)
    for number, age in ((9, 90), (10, 60), (11, 50)):  # nothing new for 50 days; 9 < 10 as numbers, not as text
        put(stopped / f"chunk_{number}.om", age)
    put(tmp_path / "dwd_icon" / "static" / "HSURF.om", 600)
    put(live / "chunk_98.om~", 90)

    def names():
        return sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*") if p.is_file())

    before = names()
    assert prune.main([str(tmp_path)]) == 0
    assert names() == before and "would delete 3 files" in capsys.readouterr().out
    assert prune.main([str(tmp_path), "--delete"]) == 0
    assert set(before) - set(names()) == {"dwd_icon/temperature_2m/chunk_98.om", "dwd_icon/temperature_2m/chunk_99.om",
                                          "cams_europe/birch_pollen/chunk_9.om"}
