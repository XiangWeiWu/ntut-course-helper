"""重新產生 data/snapshot/（需先有 data/raw）：python -m scripts.build_snapshot 115 1（省略參數則用 NTUT_TERM）"""
import sys

from backend.config import CURRENT_TERM
from backend.ingest.load import write_snapshot

if __name__ == "__main__":
    args = [int(a) for a in sys.argv[1:]] or list(CURRENT_TERM)
    for y, s in zip(args[::2], args[1::2]):
        print(write_snapshot(y, s))
    from backend.timetable import check, risk, rooms
    risk.write_snapshot()
    check.write_snapshot()
    rooms.write_snapshot()
    print("risk.json.gz, standards.json.gz, rooms.json.gz")
