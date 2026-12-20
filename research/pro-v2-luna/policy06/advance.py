"""Use a prepared pair while waiting for an image or one last verifier."""
import concurrent.futures as cf
from pathlib import Path
import sys
import time
import run04 as live


def main(head, next_case, one_verifier=False):
    # Only the immediately following pair, with no other running generations.
    queue = live.queue
    where = queue.index(head)
    assert queue[where+1] == next_case and live.node in (1, 2, 3, 4)
    assert Path(f"{next_case}.owned").exists()
    if one_verifier:
        assert live.done(head,"E").exists() and not live.done(head,"C").exists()
        assert (live.done(head,"C").parent/"verification.log").is_file()
    else:
        assert not Path(f"{head}.owned").exists()
    assert all(live.done(i, a).exists() for i in queue[:where] for a in live.arms)
    assert live.ready() and not Path("stop").exists()
    pause = Path("pause")
    pause.touch(exist_ok=False)
    try:
        time.sleep(3)
        if one_verifier:
            assert not live.done(head,"C").exists()
        else:
            assert not Path(f"{head}.owned").exists()
            assert not any(live.done(head, a).parent.exists() for a in live.arms)
        assert not any(live.done(next_case, a).parent.exists() for a in live.arms)
        live.i = next_case
        live.image = live.images.load(next_case, live.node)
        print("ADVANCE", head, next_case, time.time(), flush=True)
        with cf.ThreadPoolExecutor(1 if one_verifier else 2) as pool:
            results = list(pool.map(live.run, live.arms))
        if not all(results):
            Path("stop").touch()
            raise RuntimeError("review incomplete pair")
    finally:
        pause.unlink()
    if one_verifier:
        # With both results materialized the scheduler will skip this pair.
        live.images.release(next_case, live.image, live.node)
        print("RELEASE", next_case, flush=True)
        return
    # The normal scheduler prefetches the next image again while running head.
    # Leave it available until that prefetch has finished.
    while not all(live.done(head, a).exists() for a in live.arms):
        if Path("stop").exists():
            return
        time.sleep(15)
    live.images.release(next_case, live.image, live.node)
    print("RELEASE", next_case, flush=True)


if __name__ == "__main__":
    main(int(sys.argv[2]), int(sys.argv[3]), "--one-verifier" in sys.argv)
