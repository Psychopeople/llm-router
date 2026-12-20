"""Overlap a blocked image download with one ready, unstarted pair on this node."""
import concurrent.futures as cf
from pathlib import Path
import sys
import time
import run04 as live


def main(head, next_case):
    # Only the immediately following pair, with no other running generations.
    queue = live.queue
    where = queue.index(head)
    assert queue[where+1] == next_case and live.node in (1, 2, 3, 4)
    assert not Path(f"{head}.owned").exists() and Path(f"{next_case}.owned").exists()
    assert all(live.done(i, a).exists() for i in queue[:where] for a in live.arms)
    assert live.ready() and not Path("stop").exists()
    pause = Path("pause")
    pause.touch(exist_ok=False)
    try:
        time.sleep(3)
        assert not Path(f"{head}.owned").exists()
        assert not any(live.done(i, a).parent.exists() for i in (head, next_case) for a in live.arms)
        live.i = next_case
        live.image = live.images.load(next_case, live.node)
        print("ADVANCE", head, next_case, time.time(), flush=True)
        with cf.ThreadPoolExecutor(2) as pool:
            results = list(pool.map(live.run, live.arms))
        if not all(results):
            Path("stop").touch()
            raise RuntimeError("review incomplete pair")
    finally:
        pause.unlink()
    # The normal scheduler prefetches the next image again while running head.
    # Leave it available until that prefetch has finished.
    while not all(live.done(head, a).exists() for a in live.arms):
        if Path("stop").exists():
            return
        time.sleep(15)
    live.images.release(next_case, live.image, live.node)
    print("RELEASE", next_case, flush=True)


if __name__ == "__main__":
    main(int(sys.argv[2]), int(sys.argv[3]))
