import subprocess
import time


class Cancelled(Exception):
    pass


def run(command, check_cancelled, *, timeout=None, capture_output=False):
    check_cancelled()
    deadline = None if timeout is None else time.monotonic() + timeout
    pipe = subprocess.PIPE if capture_output else None
    with subprocess.Popen(command, stdout=pipe, stderr=pipe) as child:
        try:
            while True:
                check_cancelled()
                delay = 0.4 if deadline is None else min(0.4, deadline - time.monotonic())
                if delay <= 0:
                    raise subprocess.TimeoutExpired(command, timeout)
                try:
                    output, error = child.communicate(timeout=delay)
                    break
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if child.poll() is None:
                child.kill()
                child.communicate()
        check_cancelled()
        if child.returncode:
            raise subprocess.CalledProcessError(child.returncode, command, output, error)
        return output
