"""Cloud-led Blank / wipe helpers for CAP Edge local data."""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

WIPE_ACK_FLAG = "wipe_ack_pending"


def edge_wipe_ack_path(data_dir: Path) -> Path:
    return Path(data_dir) / WIPE_ACK_FLAG


def apply_edge_local_wipe(data_dir: Path, *, reason: str = "blank") -> None:
    """
    Scrub Edge site data for Blank. Keeps agent binary + stable hardware_id.
    Writes wipe_ack_pending so the next phone-home sends wipe_status=applied.
    """
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    keep = {"hardware_id", WIPE_ACK_FLAG}
    removed = 0
    for child in list(data_dir.iterdir()):
        if child.name in keep:
            continue
        try:
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)
            removed += 1
        except Exception as e:
            print(f"[wipe] failed to remove {child.name}: {e}")
    flag = edge_wipe_ack_path(data_dir)
    try:
        flag.write_text(
            json.dumps({"reason": (reason or "blank")[:64], "at": time.time()}),
            encoding="utf-8",
        )
    except Exception as e:
        print(f"[wipe] ack flag write failed: {e}")
    print(f"[wipe] local Blank complete reason={reason!r} removed={removed}")


def consume_wipe_ack_flag(data_dir: Path) -> bool:
    flag = edge_wipe_ack_path(data_dir)
    if not flag.is_file():
        return False
    try:
        flag.unlink(missing_ok=True)
    except Exception:
        pass
    return True
