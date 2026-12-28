"""Best-effort ILR shutdown if the acquisition process exits without cleanup.

The helper holds no hardware handles. Unexpected EOF means the parent
disappeared before acknowledging cleanup. Only re-open the matching ILR,
never a saved tty path, which might now belong to another device.
"""
from contextlib import contextmanager
import subprocess
import sys


@contextmanager
def guard(ring, old_current):
    if getattr(ring, "PRODUCT", None) != "ILR-USB":
        yield
        return
    serial = ring.ident.get("serial")
    if not serial:
        raise ValueError("IR die capture requires an identifiable ring")
    command = [sys.executable, "-m", "uscope.imager.ir_guard", str(serial)]
    if old_current is not None:
        command.append(str(old_current))
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          start_new_session=True) as proc:
        if proc.stdout.readline() != b"ready\n":
            raise RuntimeError("Could not start IR shutdown helper")
        try:
            yield
        finally:
            proc.stdin.write(b"done\n")
            proc.stdin.close()


def watch(serial, old_current=None):
    from lmled import ILR
    print("ready", flush=True)
    if sys.stdin.readline() == "done\n":
        return
    with ILR(serial_number=serial) as ring:
        if str(ring.ident.get("serial")) != serial:
            raise RuntimeError("IR serial changed during recovery")
        ring.off()
        if old_current is not None:
            ring.set_iref(old_current)


if __name__ == "__main__":
    watch(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else None)
